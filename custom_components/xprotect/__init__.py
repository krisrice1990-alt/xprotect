"""XProtect Connect: Milestone XProtect events/status in Home Assistant.

Local API Gateway only. No cloud, no camera stream/snapshot in v1.
Not affiliated with Milestone Systems.
"""

from __future__ import annotations

import logging

import voluptuous as vol
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import ConfigEntryError, HomeAssistantError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import XProtectClient, XProtectError
from .const import (
    CONF_HOST,
    CONF_PASSWORD,
    CONF_PORT,
    CONF_SITE_ID,
    CONF_SYSTEM_ID,
    CONF_USERNAME,
    CONF_USE_SSL,
    CONF_VERIFY_SSL,
    DEFAULT_MOTION_OFF_DELAY,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
    SERVICE_GOTO_PTZ_PRESET,
)
from .coordinator import XProtectCoordinator
from .protocol import canonical_host, normalize_id, system_identity

_LOGGER = logging.getLogger(__name__)
PLATFORMS = [Platform.BINARY_SENSOR]


def _clamped_option(entry: ConfigEntry, key: str, default: int, low: int, high: int) -> int:
    try:
        value = int(entry.options.get(key, default))
    except (TypeError, ValueError):
        return default
    return min(max(value, low), high)


def _derive_system_id(entry: ConfigEntry) -> tuple[str, str | None]:
    data = entry.data
    if data.get(CONF_SYSTEM_ID):
        return str(data[CONF_SYSTEM_ID]), data.get(CONF_SITE_ID)
    unique = entry.unique_id if isinstance(entry.unique_id, str) else ""
    if unique.startswith(("site:", "host:")):
        site = unique[5:] if unique.startswith("site:") else data.get(CONF_SITE_ID)
        return unique, site
    if unique and ":" not in unique:
        # v1 unique_id was the site GUID when /sites worked; the
        # host:port fallback contains a colon and falls through.
        site = normalize_id(unique)
        return f"site:{site}", site
    return system_identity(data.get(CONF_SITE_ID), data.get(CONF_HOST, "")), data.get(CONF_SITE_ID)


async def async_migrate_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """v1 -> v2: stable system identity stored in entry data."""
    if entry.version > 2:
        return False
    if entry.version == 2:
        return True
    try:
        system_id, site_id = _derive_system_id(entry)
        host = canonical_host(entry.data.get(CONF_HOST, ""))
    except Exception as err:
        _LOGGER.error("Cannot migrate XProtect entry: %s", type(err).__name__)
        return False
    data = {**entry.data, CONF_HOST: host, CONF_SYSTEM_ID: system_id}
    if site_id:
        data[CONF_SITE_ID] = site_id
    hass.config_entries.async_update_entry(
        entry, data=data, unique_id=system_id, version=2
    )
    return True


def _migrate_registries(
    hass: HomeAssistant,
    entry: ConfigEntry,
    system_id: str,
    old_prefixes: list[str] | None = None,
) -> None:
    """Move entry_id/old-system-prefixed entity/device IDs to system identity."""
    prefixes = old_prefixes or [f"{entry.entry_id}_"]
    new_prefix = f"{system_id}_"
    prefixes = [prefix for prefix in prefixes if prefix != new_prefix]
    if not prefixes:
        return
    entity_registry = er.async_get(hass)
    for reg_entry in list(entity_registry.entities.values()):
        if reg_entry.config_entry_id != entry.entry_id:
            continue
        unique_id = reg_entry.unique_id or ""
        for old_prefix in prefixes:
            if unique_id.startswith(old_prefix):
                try:
                    entity_registry.async_update_entity(
                        reg_entry.entity_id,
                        new_unique_id=new_prefix + unique_id[len(old_prefix):],
                    )
                except ValueError:
                    _LOGGER.error(
                        "XProtect entity identity collision for %s; "
                        "duplicate legacy entry needs manual cleanup",
                        reg_entry.entity_id,
                    )
                break
    device_registry = dr.async_get(hass)
    for device in list(device_registry.devices.values()):
        if entry.entry_id not in device.config_entries:
            continue
        identifiers = set(device.identifiers)
        migrated = set()
        for domain, ident in identifiers:
            replacement = None
            if domain == DOMAIN:
                for old_prefix in prefixes:
                    if ident.startswith(old_prefix):
                        replacement = new_prefix + ident[len(old_prefix):]
                        break
                if replacement is None and ident in (entry.entry_id, *[
                    prefix[:-1] for prefix in prefixes
                ]):
                    replacement = system_id
            migrated.add((domain, replacement or ident))
        if migrated != identifiers:
            try:
                device_registry.async_update_device(
                    device.id, new_identifiers=migrated
                )
            except (ValueError, HomeAssistantError):
                _LOGGER.error(
                    "XProtect device identity collision; duplicate "
                    "legacy entry needs manual cleanup"
                )


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    session = async_get_clientsession(hass)
    try:
        system_id, site_id = _derive_system_id(entry)
        client = XProtectClient(
            session,
            entry.data[CONF_HOST],
            entry.data[CONF_PORT],
            entry.data[CONF_USERNAME],
            entry.data[CONF_PASSWORD],
            use_ssl=entry.data.get(CONF_USE_SSL, True),
            verify_ssl=entry.data.get(CONF_VERIFY_SSL, True),
        )
    except (KeyError, TypeError, ValueError, XProtectError) as err:
        raise ConfigEntryError(
            "Stored XProtect connection settings are invalid; use Reconfigure"
        ) from err
    entries = hass.config_entries.async_entries(DOMAIN)
    target_system = (
        f"site:{normalize_id(site_id)}"
        if site_id and system_id.startswith("host:")
        else system_id
    )
    for other in entries:
        if other.entry_id == entry.entry_id:
            continue
        # First duplicate wins; later duplicates fail cleanly instead
        # of colliding in the registries on every retry.
        if entries.index(other) > entries.index(entry):
            continue
        try:
            other_system, _other_site = _derive_system_id(other)
        except Exception:
            continue
        if other_system in (system_id, target_system) or other.unique_id in (
            system_id,
            target_system,
        ):
            raise ConfigEntryError(
                "Duplicate XProtect system entry detected; remove the "
                "duplicate entry, then reload this one"
            )
    old_system_id = system_id
    if site_id and system_id.startswith("host:"):
        # Upgrade fallback host identity to site identity once known;
        # registry IDs are migrated below so history is preserved.
        system_id = f"site:{normalize_id(site_id)}"
    if entry.data.get(CONF_SYSTEM_ID) != system_id or entry.unique_id != system_id:
        data = {**entry.data, CONF_HOST: client.host, CONF_SYSTEM_ID: system_id}
        if site_id:
            data[CONF_SITE_ID] = site_id
        hass.config_entries.async_update_entry(
            entry, data=data, unique_id=system_id, version=2
        )
    _migrate_registries(
        hass,
        entry,
        system_id,
        old_prefixes=[f"{entry.entry_id}_", f"{old_system_id}_"],
    )
    coordinator = XProtectCoordinator(
        hass,
        entry,
        client,
        session,
        scan_interval=_clamped_option(
            entry, "scan_interval", DEFAULT_SCAN_INTERVAL, 60, 3600
        ),
        motion_off_delay=_clamped_option(
            entry, "motion_off_delay", DEFAULT_MOTION_OFF_DELAY, 5, 600
        ),
    )
    entry.runtime_data = coordinator
    # Register before first refresh so reauth/reconfigure after a
    # failed setup still triggers the single reload.
    entry.async_on_unload(entry.add_update_listener(_async_update_listener))
    try:
        await coordinator.async_config_entry_first_refresh()
    except Exception:
        entry.runtime_data = None
        raise
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    coordinator.start_websocket()
    _async_register_services(hass)
    _LOGGER.debug(
        "Set up XProtect Connect %s: %d cameras, alarms_supported=%s",
        entry.title,
        len(coordinator.data or {}),
        coordinator.alarms_supported,
    )
    return True


async def _async_update_listener(hass: HomeAssistant, entry: ConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    coordinator = getattr(entry, "runtime_data", None)
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok and coordinator is not None:
        await coordinator.async_stop()
        entry.runtime_data = None
        remaining = [
            other
            for other in hass.config_entries.async_entries(DOMAIN)
            if other.entry_id != entry.entry_id
            and getattr(other, "runtime_data", None) is not None
        ]
        if not remaining and hass.services.has_service(
            DOMAIN, SERVICE_GOTO_PTZ_PRESET
        ):
            hass.services.async_remove(DOMAIN, SERVICE_GOTO_PTZ_PRESET)
    return unload_ok


def _async_register_services(hass: HomeAssistant) -> None:
    if hass.services.has_service(DOMAIN, SERVICE_GOTO_PTZ_PRESET):
        return

    async def _goto_ptz_preset(call: ServiceCall) -> None:
        camera_id = str(call.data["camera_id"]).strip().lower().strip("{}")
        preset = call.data["preset"]
        wanted_entry = call.data.get("config_entry_id")
        matches = []
        for entry in hass.config_entries.async_entries(DOMAIN):
            coordinator = getattr(entry, "runtime_data", None)
            if coordinator is None:
                continue
            if wanted_entry and entry.entry_id != wanted_entry:
                continue
            if camera_id in (coordinator.data or {}):
                matches.append((entry, coordinator))
        if not matches:
            raise HomeAssistantError(
                f"Camera {camera_id} not found in any XProtect Connect entry"
            )
        if len(matches) > 1:
            raise HomeAssistantError(
                "Camera ID exists in multiple XProtect entries; "
                "pass config_entry_id to choose one"
            )
        _entry, coordinator = matches[0]
        try:
            preset_id = preset
            presets = await coordinator.client.async_ptz_presets(camera_id)
            for item in presets:
                name = item.get("displayName") or item.get("name")
                if name == preset and item.get("id"):
                    preset_id = str(item["id"])
                    break
            await coordinator.client.async_goto_ptz_preset(camera_id, preset_id)
        except XProtectError as err:
            raise HomeAssistantError(str(err)) from err

    hass.services.async_register(
        DOMAIN,
        SERVICE_GOTO_PTZ_PRESET,
        _goto_ptz_preset,
        schema=vol.Schema(
            {
                vol.Required("camera_id"): cv.string,
                vol.Required("preset"): cv.string,
                vol.Optional("config_entry_id"): cv.string,
            }
        ),
    )
