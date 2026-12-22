"""Settings backup so delete + re-add restores XProtect settings.

Snapshots live in Home Assistant's .storage via the Store helper --
the same place (and protection level) as HA's own config-entry
storage, which already holds the password. Nothing is written to
/config in plaintext. A snapshot survives config-entry deletion;
xprotect.clear_settings_backup removes it.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

from .const import CONF_HOST, CONF_SYSTEM_ID, CONF_USERNAME, DOMAIN

_LOGGER = logging.getLogger(__name__)

STORE_KEY = f"{DOMAIN}.settings_backup"
STORE_VERSION = 1
MAX_SNAPSHOTS = 10
_HASS_DATA_KEY = f"{DOMAIN}_settings_backup_store"
_LOCK_KEY = f"{DOMAIN}_settings_backup_lock"
_CUSTOM_FIELDS = ("name", "area_id", "disabled_by", "icon")


def snapshot_key(data: dict[str, Any]) -> str:
    """One snapshot per system; host+username when no system id yet."""
    system_id = data.get(CONF_SYSTEM_ID)
    if system_id:
        return f"system:{system_id}"
    host = str(data.get(CONF_HOST, "")).strip().lower()
    username = str(data.get(CONF_USERNAME, "")).strip().lower()
    return f"host:{host}|{username}"


def _field_value(value: Any) -> Any:
    # Registry disabled_by is an enum; store its plain value.
    return getattr(value, "value", value)


def collect_entity_customizations(registry: Any, entry_id: str) -> dict[str, dict[str, Any]]:
    """unique_id -> user-set registry fields for this entry's entities."""
    customizations: dict[str, dict[str, Any]] = {}
    entities = getattr(registry, "entities", {}) or {}
    for reg_entry in list(entities.values()):
        if getattr(reg_entry, "config_entry_id", None) != entry_id:
            continue
        unique_id = getattr(reg_entry, "unique_id", None)
        if not unique_id:
            continue
        fields = {}
        for field in _CUSTOM_FIELDS:
            value = _field_value(getattr(reg_entry, field, None))
            if value is None:
                continue
            # Only a user's own disable is a customization; config-entry
            # or integration disables are state, not a user choice, and
            # must not be captured or re-applied.
            if field == "disabled_by" and value != "user":
                continue
            fields[field] = value
        if fields:
            customizations[str(unique_id)] = fields
    return customizations


def apply_entity_customizations(
    registry: Any,
    entry_id: str,
    customizations: dict[str, Any] | None,
    disabled_by_factory: Any = None,
    valid_area_ids: Any = None,
) -> int:
    """Re-apply saved customizations; never overwrite a current value.

    Only fields that are currently unset are filled in, so a
    customization made after restore always wins. Returns how many
    entities were updated.
    """
    if not customizations:
        return 0
    entities = getattr(registry, "entities", {}) or {}
    updated = 0
    for reg_entry in list(entities.values()):
        if getattr(reg_entry, "config_entry_id", None) != entry_id:
            continue
        saved = customizations.get(str(getattr(reg_entry, "unique_id", "")))
        if not isinstance(saved, dict):
            continue
        changes: dict[str, Any] = {}
        for field in _CUSTOM_FIELDS:
            if field not in saved or saved[field] is None:
                continue
            if _field_value(getattr(reg_entry, field, None)) is not None:
                continue
            value = saved[field]
            if field == "disabled_by":
                if value != "user":
                    continue
                if disabled_by_factory is not None:
                    try:
                        value = disabled_by_factory(value)
                    except Exception:
                        continue
            if (
                field == "area_id"
                and valid_area_ids is not None
                and value not in valid_area_ids
            ):
                # Area was deleted since the snapshot; skip only this
                # field so name/icon/disabled still restore.
                continue
            changes[field] = value
        # Apply field by field: one bad field (e.g. a dead area_id the
        # registry rejects) must not lose the other customizations.
        applied = False
        for field, value in changes.items():
            try:
                registry.async_update_entity(
                    reg_entry.entity_id, **{field: value}
                )
                applied = True
            except Exception:
                _LOGGER.warning(
                    "Could not restore %s customization for %s",
                    field,
                    getattr(reg_entry, "entity_id", "?"),
                )
        if applied:
            updated += 1
    return updated


def make_snapshot(
    *,
    data: dict[str, Any],
    options: dict[str, Any] | None,
    title: str,
    entity_customizations: dict[str, Any] | None = None,
    saved_at: float | None = None,
) -> dict[str, Any]:
    return {
        "data": dict(data),
        "options": dict(options or {}),
        "title": title,
        "entity_customizations": dict(entity_customizations or {}),
        "saved_at": time.time() if saved_at is None else saved_at,
    }


def _valid_snapshots(raw: Any) -> dict[str, dict[str, Any]]:
    if not isinstance(raw, dict):
        return {}
    snapshots = raw.get("snapshots")
    if not isinstance(snapshots, dict):
        return {}
    valid = {}
    for key, snapshot in snapshots.items():
        if not isinstance(snapshot, dict):
            continue
        data = snapshot.get("data")
        if not isinstance(data, dict) or not data.get(CONF_HOST):
            continue
        options = snapshot.get("options", {})
        title = snapshot.get("title", "")
        customizations = snapshot.get("entity_customizations", {})
        saved_at = snapshot.get("saved_at", 0)
        if not isinstance(options, dict) or not isinstance(title, str):
            continue
        if not isinstance(customizations, dict):
            continue
        if isinstance(saved_at, bool) or not isinstance(saved_at, (int, float)):
            continue
        normalized = dict(snapshot)
        normalized["options"] = options
        normalized["title"] = title
        normalized["entity_customizations"] = customizations
        normalized["saved_at"] = saved_at
        valid[str(key)] = normalized
    return valid


def _union_customizations(
    old: Any, new: Any
) -> dict[str, dict[str, Any]]:
    """Union saved + current customizations; current wins per field.

    A setup-time snapshot only sees currently-registered entities, so
    replacing wholesale would clobber customizations of entities not
    yet (or no longer) registered.
    """
    merged: dict[str, dict[str, Any]] = {}
    for source in (old, new):
        if not isinstance(source, dict):
            continue
        for unique_id, fields in source.items():
            if not isinstance(fields, dict):
                continue
            merged.setdefault(str(unique_id), {}).update(fields)
    return merged


def merge_snapshot(
    snapshots: dict[str, dict[str, Any]], snapshot: dict[str, Any]
) -> dict[str, dict[str, Any]]:
    """Insert/replace one snapshot, prune oldest beyond the cap."""
    merged = dict(snapshots)
    key = snapshot_key(snapshot["data"])
    previous = merged.get(key)
    if isinstance(previous, dict):
        snapshot = dict(snapshot)
        snapshot["entity_customizations"] = _union_customizations(
            previous.get("entity_customizations"),
            snapshot.get("entity_customizations"),
        )
    merged[key] = snapshot
    if len(merged) > MAX_SNAPSHOTS:
        def _saved_at(item: Any) -> float:
            value = item[1].get("saved_at", 0) if isinstance(item[1], dict) else 0
            return value if isinstance(value, (int, float)) and not isinstance(value, bool) else 0

        ordered = sorted(merged.items(), key=_saved_at)
        merged = dict(ordered[-MAX_SNAPSHOTS:])
    return merged


def _get_store(hass: Any) -> Any:
    store = hass.data.get(_HASS_DATA_KEY)
    if store is None:
        from homeassistant.helpers.storage import Store

        store = Store(hass, STORE_VERSION, STORE_KEY)
        hass.data[_HASS_DATA_KEY] = store
    return store


def _get_lock(hass: Any) -> asyncio.Lock:
    lock = hass.data.get(_LOCK_KEY)
    if lock is None:
        lock = asyncio.Lock()
        hass.data[_LOCK_KEY] = lock
    return lock


async def _async_load_raw(hass: Any) -> tuple[Any, bool]:
    """(raw store content, read_ok). None content = no backup yet."""
    try:
        return await _get_store(hass).async_load(), True
    except Exception:
        _LOGGER.warning("Could not read XProtect settings backup")
        return None, False


async def async_load_snapshots(hass: Any) -> dict[str, dict[str, Any]]:
    raw, _ok = await _async_load_raw(hass)
    return _valid_snapshots(raw)


async def async_save_snapshot(hass: Any, snapshot: dict[str, Any]) -> None:
    # Lock the whole load-merge-save so concurrent entry setups cannot
    # clobber each other's snapshots.
    async with _get_lock(hass):
        raw, ok = await _async_load_raw(hass)
        if not ok:
            # Never overwrite a backup we could not read: other
            # systems' snapshots would be lost.
            raise RuntimeError("settings backup unreadable; save aborted")
        if raw is None:
            existing: dict[str, Any] = {}
        elif isinstance(raw, dict) and isinstance(raw.get("snapshots"), dict):
            # Preserve entries verbatim (including any this version
            # cannot validate) instead of silently dropping them.
            existing = dict(raw["snapshots"])
        else:
            raise RuntimeError("settings backup corrupt; save aborted")
        snapshots = merge_snapshot(existing, snapshot)
        await _get_store(hass).async_save({"snapshots": snapshots})


async def async_clear_snapshots(hass: Any) -> None:
    async with _get_lock(hass):
        await _get_store(hass).async_remove()


async def async_snapshot_entry(hass: Any, entry: Any) -> None:
    """Snapshot one config entry; failure never breaks setup/unload."""
    try:
        from homeassistant.helpers import entity_registry as er

        customizations = collect_entity_customizations(
            er.async_get(hass), entry.entry_id
        )
        await async_save_snapshot(
            hass,
            make_snapshot(
                data=dict(entry.data),
                options=dict(entry.options or {}),
                title=entry.title,
                entity_customizations=customizations,
            ),
        )
    except Exception:
        _LOGGER.warning("Could not save XProtect settings backup", exc_info=True)


async def async_restore_entity_customizations(hass: Any, entry: Any) -> None:
    """After platforms load, fill in saved customizations for this entry."""
    try:
        snapshots = await async_load_snapshots(hass)
        snapshot = snapshots.get(snapshot_key(dict(entry.data)))
        if not snapshot:
            return
        from homeassistant.helpers import entity_registry as er

        valid_area_ids = None
        try:
            from homeassistant.helpers import area_registry as ar

            valid_area_ids = {
                area.id for area in ar.async_get(hass).areas.values()
            }
        except Exception:
            valid_area_ids = None
        apply_entity_customizations(
            er.async_get(hass),
            entry.entry_id,
            snapshot.get("entity_customizations"),
            disabled_by_factory=getattr(er, "RegistryEntryDisabler", None),
            valid_area_ids=valid_area_ids,
        )
    except Exception:
        _LOGGER.warning(
            "Could not restore XProtect entity customizations", exc_info=True
        )
