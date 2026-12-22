"""XProtect: Milestone XProtect in Home Assistant.

Local API Gateway only. No cloud. Not affiliated with Milestone Systems.
"""

from __future__ import annotations

import logging

import voluptuous as vol
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, ServiceCall, SupportsResponse
from homeassistant.exceptions import ConfigEntryError, HomeAssistantError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import XProtectClient, XProtectError
from .backup import (
    async_clear_snapshots,
    async_restore_entity_customizations,
    async_snapshot_entry,
)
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
    ALL_SERVICES,
    DOMAIN,
    SERVICE_ACKNOWLEDGE_ALARM,
    SERVICE_CLEAR_SETTINGS_BACKUP,
    SERVICE_CLOSE_ALARM,
    SERVICE_CREATE_BOOKMARK,
    SERVICE_CREATE_EVIDENCE_LOCK,
    SERVICE_GET_PTZ_ABSOLUTE_POSITION,
    SERVICE_GET_STORED_EVENTS,
    SERVICE_GOTO_PTZ_PRESET,
    SERVICE_PTZ_MOVE,
    SERVICE_PTZ_MOVE_START,
    SERVICE_PTZ_MOVE_STOP,
    SERVICE_SET_PLAYBACK,
    SERVICE_SET_PTZ_ABSOLUTE_POSITION,
    SERVICE_TRIGGER_ALARM,
    SERVICE_TRIGGER_USER_DEFINED_EVENT,
    SERVICE_UPDATE_ALARM,
)
from .coordinator import XProtectCoordinator
from .protocol import (
    PLAYBACK_SPEED_MAX,
    canonical_host,
    normalize_id,
    parse_playback_start,
    ptz_move_message,
    ptz_move_start_message,
    resolve_named_id,
    system_identity,
)

_LOGGER = logging.getLogger(__name__)
PLATFORMS = [
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.CAMERA,
    Platform.DATETIME,
    Platform.NUMBER,
    Platform.SELECT,
    Platform.SENSOR,
    Platform.SWITCH,
]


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


async def async_setup(hass: HomeAssistant, config: dict) -> bool:
    _async_register_services(hass)
    return True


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
    # Delete + re-add restore: fill in saved entity customizations,
    # then snapshot current settings so removal keeps them.
    await async_restore_entity_customizations(hass, entry)
    await async_snapshot_entry(hass, entry)
    _LOGGER.debug(
        "Set up XProtect %s: %d cameras, devices=%s, alarms_supported=%s",
        entry.title,
        len(coordinator.data or {}),
        {k: len(v) for k, v in coordinator.devices.items()},
        coordinator.alarms_supported,
    )
    return True


async def _async_update_listener(hass: HomeAssistant, entry: ConfigEntry) -> None:
    # Options/data just changed; snapshot before the reload unloads.
    await async_snapshot_entry(hass, entry)
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    # Capture latest settings/customizations; deletion unloads first,
    # so this is what a later re-add restores from.
    await async_snapshot_entry(hass, entry)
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
        if not remaining:
            for service in ALL_SERVICES:
                # Keep clear_settings_backup registered after removal
                # so the backup can still be deleted afterwards.
                if service == SERVICE_CLEAR_SETTINGS_BACKUP:
                    continue
                if hass.services.has_service(DOMAIN, service):
                    hass.services.async_remove(DOMAIN, service)
    return unload_ok


def _coordinators(hass: HomeAssistant, wanted_entry: str | None):
    matches = []
    for entry in hass.config_entries.async_entries(DOMAIN):
        coordinator = getattr(entry, "runtime_data", None)
        if coordinator is None:
            continue
        if wanted_entry and entry.entry_id != wanted_entry:
            continue
        matches.append((entry, coordinator))
    return matches


def _pick_coordinator(hass: HomeAssistant, call: ServiceCall, camera_id: str | None = None):
    matches = _coordinators(hass, call.data.get("config_entry_id"))
    if camera_id is not None:
        matches = [
            (entry, coordinator)
            for entry, coordinator in matches
            if camera_id in (coordinator.data or {})
        ]
        if not matches:
            raise HomeAssistantError(
                f"Camera {camera_id} not found in any XProtect entry"
            )
    if not matches:
        raise HomeAssistantError("No XProtect entry is set up")
    if len(matches) > 1:
        raise HomeAssistantError(
            "Multiple XProtect entries match; pass config_entry_id to choose one"
        )
    return matches[0][1]


def _camera_id(call: ServiceCall) -> str:
    return str(call.data["camera_id"]).strip().lower().strip("{}")


def _iso(value) -> str:
    """Service datetime field -> ISO 8601 UTC string."""
    if hasattr(value, "isoformat"):
        text = value.isoformat()
    else:
        text = str(value).strip()
    return text.replace("+00:00", "Z")


def _async_register_services(hass: HomeAssistant) -> None:
    if hass.services.has_service(DOMAIN, SERVICE_GOTO_PTZ_PRESET):
        return

    async def _goto_ptz_preset(call: ServiceCall) -> None:
        camera_id = _camera_id(call)
        preset = call.data["preset"]
        coordinator = _pick_coordinator(hass, call, camera_id)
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

    async def _set_ptz_absolute_position(call: ServiceCall) -> None:
        camera_id = _camera_id(call)
        coordinator = _pick_coordinator(hass, call, camera_id)
        try:
            await coordinator.client.async_set_ptz_absolute_position(
                camera_id,
                float(call.data["pan"]),
                float(call.data["tilt"]),
                float(call.data["zoom"]),
            )
        except XProtectError as err:
            raise HomeAssistantError(str(err)) from err

    async def _get_ptz_absolute_position(call: ServiceCall) -> dict:
        camera_id = _camera_id(call)
        coordinator = _pick_coordinator(hass, call, camera_id)
        try:
            return await coordinator.client.async_ptz_absolute_position(camera_id)
        except XProtectError as err:
            raise HomeAssistantError(str(err)) from err

    async def _trigger_user_defined_event(call: ServiceCall) -> None:
        coordinator = _pick_coordinator(hass, call)
        wanted = str(call.data["event"])
        event_id = resolve_named_id(coordinator.user_defined_events, wanted)
        if event_id is None:
            # Accept a raw event-type ID even if discovery missed it.
            event_id = normalize_id(wanted)
        if not event_id:
            raise HomeAssistantError(f"User-defined event {wanted!r} not found")
        try:
            await coordinator.client.async_trigger_event(event_id)
        except XProtectError as err:
            raise HomeAssistantError(str(err)) from err

    async def _get_stored_events(call: ServiceCall) -> dict:
        coordinator = _pick_coordinator(hass, call)
        try:
            events = await coordinator.client.async_stored_events(
                page=int(call.data.get("page", 0)),
                size=int(call.data.get("size", 10)),
            )
        except XProtectError as err:
            raise HomeAssistantError(str(err)) from err
        return {"events": events}

    async def _update_alarm(
        call: ServiceCall,
        *,
        state_name: str | None = None,
    ) -> None:
        coordinator = _pick_coordinator(hass, call)
        alarm_id = str(call.data["alarm_id"]).strip().lower().strip("{}")
        try:
            state_id = None
            wanted_state = state_name or call.data.get("state")
            if wanted_state:
                _supported, states = await coordinator.client.async_alarm_states()
                state_id = resolve_named_id(states, str(wanted_state))
                if state_id is None:
                    raise HomeAssistantError(
                        f"Alarm state {wanted_state!r} not found on this system"
                    )
            priority_id = None
            if call.data.get("priority"):
                _supported, priorities = (
                    await coordinator.client.async_alarm_priorities()
                )
                priority_id = resolve_named_id(
                    priorities, str(call.data["priority"])
                )
                if priority_id is None:
                    raise HomeAssistantError(
                        f"Alarm priority {call.data['priority']!r} not found"
                    )
            await coordinator.client.async_update_alarm(
                alarm_id,
                state_id=state_id,
                priority_id=priority_id,
                comment=call.data.get("comment"),
                reason_for_closing=call.data.get("reason_for_closing"),
            )
        except XProtectError as err:
            raise HomeAssistantError(str(err)) from err
        await coordinator.async_request_refresh()

    async def _acknowledge_alarm(call: ServiceCall) -> None:
        await _update_alarm(call, state_name="In progress")

    async def _close_alarm(call: ServiceCall) -> None:
        await _update_alarm(call, state_name="Closed")

    async def _update_alarm_service(call: ServiceCall) -> None:
        await _update_alarm(call)

    async def _trigger_alarm(call: ServiceCall) -> dict:
        camera_id = _camera_id(call)
        coordinator = _pick_coordinator(hass, call, camera_id)
        try:
            alarm = await coordinator.client.async_trigger_alarm(
                name=str(call.data["name"]),
                message=str(call.data.get("message") or ""),
                source_id=camera_id,
            )
        except XProtectError as err:
            raise HomeAssistantError(str(err)) from err
        await coordinator.async_request_refresh()
        return {"alarm": alarm}

    async def _create_bookmark(call: ServiceCall) -> None:
        camera_id = _camera_id(call)
        coordinator = _pick_coordinator(hass, call, camera_id)
        triggered = _iso(call.data["time_triggered"])
        try:
            await coordinator.client.async_create_bookmark(
                camera_id=camera_id,
                header=str(call.data["header"]),
                description=call.data.get("description"),
                time_begin=_iso(call.data.get("time_begin") or triggered),
                time_triggered=triggered,
                time_end=_iso(call.data.get("time_end") or triggered),
                reference=call.data.get("reference"),
            )
        except XProtectError as err:
            raise HomeAssistantError(str(err)) from err

    async def _create_evidence_lock(call: ServiceCall) -> None:
        camera_id = _camera_id(call)
        coordinator = _pick_coordinator(hass, call, camera_id)
        tag = _iso(call.data["tag_time"])
        try:
            await coordinator.client.async_create_evidence_lock(
                camera_id=camera_id,
                header=str(call.data["header"]),
                description=call.data.get("description"),
                start_time=_iso(call.data.get("start_time") or tag),
                tag_time=tag,
                end_time=_iso(call.data.get("end_time") or tag),
                retention_expire=(
                    _iso(call.data["retention_expire"])
                    if call.data.get("retention_expire")
                    else None
                ),
                reference=call.data.get("reference"),
            )
        except XProtectError as err:
            raise HomeAssistantError(str(err)) from err

    async def _set_playback(call: ServiceCall) -> None:
        camera_id = _camera_id(call)
        coordinator = _pick_coordinator(hass, call, camera_id)
        settings = coordinator.playback_settings(camera_id)
        if call.data.get("start_time") is not None:
            settings.start_iso = parse_playback_start(call.data["start_time"])
        if call.data.get("speed") is not None:
            speed = float(call.data["speed"])
            if not (0 < speed <= PLAYBACK_SPEED_MAX):
                raise HomeAssistantError(
                    f"Playback speed must be > 0 and <= {PLAYBACK_SPEED_MAX:g}"
                )
            settings.speed = speed
        if call.data.get("skip_gaps") is not None:
            settings.skip_gaps = bool(call.data["skip_gaps"])
        coordinator._notify()

    async def _ptz_move_start(call: ServiceCall) -> None:
        camera_id = _camera_id(call)
        coordinator = _pick_coordinator(hass, call, camera_id)
        try:
            message = ptz_move_start_message(
                pan=int(call.data.get("pan", 0)),
                tilt=int(call.data.get("tilt", 0)),
                zoom=int(call.data.get("zoom", 0)),
                pan_speed=float(call.data.get("pan_speed", 0.5)),
                tilt_speed=float(call.data.get("tilt_speed", 0.5)),
                zoom_speed=float(call.data.get("zoom_speed", 0.5)),
            )
            await coordinator.ptz_manager.async_move_start(
                camera_id,
                message,
                duration=float(call.data.get("duration", 10)),
            )
        except (ValueError, XProtectError) as err:
            raise HomeAssistantError(str(err)) from err

    async def _ptz_move_stop(call: ServiceCall) -> None:
        camera_id = _camera_id(call)
        coordinator = _pick_coordinator(hass, call, camera_id)
        try:
            await coordinator.ptz_manager.async_move_stop(camera_id)
        except XProtectError as err:
            raise HomeAssistantError(str(err)) from err

    async def _ptz_move(call: ServiceCall) -> dict:
        camera_id = _camera_id(call)
        coordinator = _pick_coordinator(hass, call, camera_id)
        try:
            message = ptz_move_message(str(call.data["direction"]))
            response = await coordinator.ptz_manager.async_move_step(
                camera_id, message
            )
        except (ValueError, XProtectError) as err:
            raise HomeAssistantError(str(err)) from err
        return {"response": response}

    async def _clear_settings_backup(call: ServiceCall) -> None:
        await async_clear_snapshots(hass)

    entry_field = {vol.Optional("config_entry_id"): cv.string}
    camera_fields = {vol.Required("camera_id"): cv.string, **entry_field}
    registrations = [
        (
            SERVICE_GOTO_PTZ_PRESET,
            _goto_ptz_preset,
            vol.Schema({**camera_fields, vol.Required("preset"): cv.string}),
            SupportsResponse.NONE,
        ),
        (
            SERVICE_SET_PTZ_ABSOLUTE_POSITION,
            _set_ptz_absolute_position,
            vol.Schema(
                {
                    **camera_fields,
                    vol.Required("pan"): vol.Coerce(float),
                    vol.Required("tilt"): vol.Coerce(float),
                    vol.Required("zoom"): vol.Coerce(float),
                }
            ),
            SupportsResponse.NONE,
        ),
        (
            SERVICE_GET_PTZ_ABSOLUTE_POSITION,
            _get_ptz_absolute_position,
            vol.Schema(camera_fields),
            SupportsResponse.OPTIONAL,
        ),
        (
            SERVICE_TRIGGER_USER_DEFINED_EVENT,
            _trigger_user_defined_event,
            vol.Schema({vol.Required("event"): cv.string, **entry_field}),
            SupportsResponse.NONE,
        ),
        (
            SERVICE_GET_STORED_EVENTS,
            _get_stored_events,
            vol.Schema(
                {
                    vol.Optional("page", default=0): vol.Coerce(int),
                    vol.Optional("size", default=10): vol.Coerce(int),
                    **entry_field,
                }
            ),
            SupportsResponse.OPTIONAL,
        ),
        (
            SERVICE_ACKNOWLEDGE_ALARM,
            _acknowledge_alarm,
            vol.Schema(
                {
                    vol.Required("alarm_id"): cv.string,
                    vol.Optional("comment"): cv.string,
                    **entry_field,
                }
            ),
            SupportsResponse.NONE,
        ),
        (
            SERVICE_CLOSE_ALARM,
            _close_alarm,
            vol.Schema(
                {
                    vol.Required("alarm_id"): cv.string,
                    vol.Optional("comment"): cv.string,
                    vol.Optional("reason_for_closing"): cv.string,
                    **entry_field,
                }
            ),
            SupportsResponse.NONE,
        ),
        (
            SERVICE_UPDATE_ALARM,
            _update_alarm_service,
            vol.Schema(
                {
                    vol.Required("alarm_id"): cv.string,
                    vol.Optional("state"): cv.string,
                    vol.Optional("priority"): cv.string,
                    vol.Optional("comment"): cv.string,
                    vol.Optional("reason_for_closing"): cv.string,
                    **entry_field,
                }
            ),
            SupportsResponse.NONE,
        ),
        (
            SERVICE_TRIGGER_ALARM,
            _trigger_alarm,
            vol.Schema(
                {
                    **camera_fields,
                    vol.Required("name"): cv.string,
                    vol.Optional("message"): cv.string,
                }
            ),
            SupportsResponse.OPTIONAL,
        ),
        (
            SERVICE_CREATE_BOOKMARK,
            _create_bookmark,
            vol.Schema(
                {
                    **camera_fields,
                    vol.Required("header"): cv.string,
                    vol.Optional("description"): cv.string,
                    vol.Required("time_triggered"): cv.datetime,
                    vol.Optional("time_begin"): cv.datetime,
                    vol.Optional("time_end"): cv.datetime,
                    vol.Optional("reference"): cv.string,
                }
            ),
            SupportsResponse.NONE,
        ),
        (
            SERVICE_CREATE_EVIDENCE_LOCK,
            _create_evidence_lock,
            vol.Schema(
                {
                    **camera_fields,
                    vol.Required("header"): cv.string,
                    vol.Optional("description"): cv.string,
                    vol.Required("tag_time"): cv.datetime,
                    vol.Optional("start_time"): cv.datetime,
                    vol.Optional("end_time"): cv.datetime,
                    vol.Optional("retention_expire"): cv.datetime,
                    vol.Optional("reference"): cv.string,
                }
            ),
            SupportsResponse.NONE,
        ),
        (
            SERVICE_SET_PLAYBACK,
            _set_playback,
            vol.Schema(
                {
                    **camera_fields,
                    vol.Optional("start_time"): cv.datetime,
                    vol.Optional("speed"): vol.Coerce(float),
                    vol.Optional("skip_gaps"): cv.boolean,
                }
            ),
            SupportsResponse.NONE,
        ),
        (
            SERVICE_PTZ_MOVE_START,
            _ptz_move_start,
            vol.Schema(
                {
                    **camera_fields,
                    vol.Optional("pan", default=0): vol.Coerce(int),
                    vol.Optional("tilt", default=0): vol.Coerce(int),
                    vol.Optional("zoom", default=0): vol.Coerce(int),
                    vol.Optional("pan_speed", default=0.5): vol.Coerce(float),
                    vol.Optional("tilt_speed", default=0.5): vol.Coerce(float),
                    vol.Optional("zoom_speed", default=0.5): vol.Coerce(float),
                    vol.Optional("duration", default=10): vol.Coerce(float),
                }
            ),
            SupportsResponse.NONE,
        ),
        (
            SERVICE_PTZ_MOVE_STOP,
            _ptz_move_stop,
            vol.Schema(camera_fields),
            SupportsResponse.NONE,
        ),
        (
            SERVICE_PTZ_MOVE,
            _ptz_move,
            vol.Schema(
                {**camera_fields, vol.Required("direction"): cv.string}
            ),
            SupportsResponse.OPTIONAL,
        ),
        (
            SERVICE_CLEAR_SETTINGS_BACKUP,
            _clear_settings_backup,
            vol.Schema({}),
            SupportsResponse.NONE,
        ),
    ]
    for service, handler, schema, supports_response in registrations:
        hass.services.async_register(
            DOMAIN,
            service,
            handler,
            schema=schema,
            supports_response=supports_response,
        )
