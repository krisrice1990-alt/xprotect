"""Switches: XProtect outputs and playback skip-gaps control."""

from __future__ import annotations

import logging
from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .api import XProtectError
from .coordinator import XProtectCoordinator
from .entity import XProtectDeviceEntity
from .playback_controls import XProtectPlaybackControl

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    coordinator: XProtectCoordinator = entry.runtime_data
    known: set[str] = set()

    def _add_new() -> None:
        entities = []
        for device in coordinator.devices.get("outputs", {}).values():
            if device.id not in known:
                known.add(device.id)
                entities.append(XProtectOutputSwitch(coordinator, entry, device))
        for camera in (coordinator.data or {}).values():
            key = f"playback:{camera.id}"
            if key not in known:
                known.add(key)
                entities.append(
                    XProtectPlaybackSkipGaps(coordinator, entry, camera)
                )
        if entities:
            async_add_entities(entities)

    _add_new()
    entry.async_on_unload(coordinator.add_listener(_add_new))


class XProtectOutputSwitch(XProtectDeviceEntity, SwitchEntity):
    _suffix = "output"
    _attr_translation_key = "output"

    @property
    def is_on(self) -> bool | None:
        state = self._state
        return state.active if state else None

    async def _task(self, task: str) -> None:
        try:
            await self.coordinator.client.async_output_task(self._device_id, task)
        except XProtectError as err:
            raise HomeAssistantError(str(err)) from err
        # State truth comes from the event websocket; nudge a refresh
        # so a missed event does not leave a stale switch forever.
        self.async_write_ha_state()

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self._task("Activate")

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._task("Deactivate")


class XProtectPlaybackSkipGaps(XProtectPlaybackControl, SwitchEntity):
    """Skip gaps between recorded sequences (applies on open)."""

    _suffix = "playback_skip_gaps"
    _attr_translation_key = "playback_skip_gaps"
    _attr_icon = "mdi:fast-forward"

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        last = await self.async_get_last_state()
        if last is not None and last.state in ("on", "off"):
            self.settings.skip_gaps = last.state == "on"

    @property
    def is_on(self) -> bool:
        return self.settings.skip_gaps

    async def async_turn_on(self, **kwargs: Any) -> None:
        self.settings.skip_gaps = True
        self.async_write_ha_state()

    async def async_turn_off(self, **kwargs: Any) -> None:
        self.settings.skip_gaps = False
        self.async_write_ha_state()
