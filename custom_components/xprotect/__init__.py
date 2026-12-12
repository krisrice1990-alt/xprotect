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
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import XProtectClient, XProtectError
from .const import (
    CONF_HOST,
    CONF_PASSWORD,
    CONF_PORT,
    CONF_USERNAME,
    CONF_USE_SSL,
    CONF_VERIFY_SSL,
    DEFAULT_MOTION_OFF_DELAY,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
    SERVICE_GOTO_PTZ_PRESET,
)
from .coordinator import XProtectCoordinator

_LOGGER = logging.getLogger(__name__)
PLATFORMS = [Platform.BINARY_SENSOR]


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    session = async_get_clientsession(hass)
    client = XProtectClient(
        session,
        entry.data[CONF_HOST],
        entry.data[CONF_PORT],
        entry.data[CONF_USERNAME],
        entry.data[CONF_PASSWORD],
        use_ssl=entry.data.get(CONF_USE_SSL, True),
        verify_ssl=entry.data.get(CONF_VERIFY_SSL, True),
    )
    coordinator = XProtectCoordinator(
        hass,
        entry,
        client,
        session,
        scan_interval=entry.options.get("scan_interval", DEFAULT_SCAN_INTERVAL),
        motion_off_delay=entry.options.get(
            "motion_off_delay", DEFAULT_MOTION_OFF_DELAY
        ),
    )
    await coordinator.async_config_entry_first_refresh()
    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = coordinator
    entry.async_on_unload(entry.add_update_listener(_async_update_listener))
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
    coordinator: XProtectCoordinator | None = hass.data.get(DOMAIN, {}).get(
        entry.entry_id
    )
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok and coordinator is not None:
        await coordinator.async_stop()
        hass.data[DOMAIN].pop(entry.entry_id, None)
    return unload_ok


def _async_register_services(hass: HomeAssistant) -> None:
    if hass.services.has_service(DOMAIN, SERVICE_GOTO_PTZ_PRESET):
        return

    async def _goto_ptz_preset(call: ServiceCall) -> None:
        camera_id = call.data["camera_id"]
        preset = call.data["preset"]
        errors: list[str] = []
        for coordinator in hass.data.get(DOMAIN, {}).values():
            if camera_id not in (coordinator.data or {}):
                continue
            try:
                preset_id = preset
                # Accept a preset name as well as an id.
                presets = await coordinator.client.async_ptz_presets(camera_id)
                for item in presets:
                    name = item.get("displayName") or item.get("name")
                    if name == preset and item.get("id"):
                        preset_id = str(item["id"])
                        break
                await coordinator.client.async_goto_ptz_preset(camera_id, preset_id)
                return
            except XProtectError as err:
                errors.append(str(err))
        if errors:
            raise HomeAssistantError(errors[0])
        raise HomeAssistantError(
            f"Camera {camera_id} not found in any XProtect Connect entry"
        )

    hass.services.async_register(
        DOMAIN,
        SERVICE_GOTO_PTZ_PRESET,
        _goto_ptz_preset,
        schema=vol.Schema(
            {
                vol.Required("camera_id"): cv.string,
                vol.Required("preset"): cv.string,
            }
        ),
    )
