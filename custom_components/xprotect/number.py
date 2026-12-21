"""Number: recorded-playback speed per camera.

Gateway range is > 0 and <= 32; audio only plays at exactly 1.0.
Applies when the playback camera entity is opened.
"""

from __future__ import annotations

from homeassistant.components.number import NumberEntity, NumberMode
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .coordinator import XProtectCoordinator
from .playback_controls import XProtectPlaybackControl
from .protocol import PLAYBACK_SPEED_MAX, PLAYBACK_SPEED_MIN


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    coordinator: XProtectCoordinator = entry.runtime_data
    known: set[str] = set()

    def _add_new() -> None:
        entities = []
        for camera in (coordinator.data or {}).values():
            if camera.id not in known:
                known.add(camera.id)
                entities.append(
                    XProtectPlaybackSpeed(coordinator, entry, camera)
                )
        if entities:
            async_add_entities(entities)

    _add_new()
    entry.async_on_unload(coordinator.add_listener(_add_new))


class XProtectPlaybackSpeed(XProtectPlaybackControl, NumberEntity):
    _suffix = "playback_speed"
    _attr_name = "Playback speed (applies on open)"
    _attr_icon = "mdi:play-speed"
    _attr_native_min_value = PLAYBACK_SPEED_MIN
    _attr_native_max_value = PLAYBACK_SPEED_MAX
    _attr_native_step = 0.25
    _attr_mode = NumberMode.BOX

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        last = await self.async_get_last_state()
        if last is not None:
            try:
                value = float(last.state)
            except (TypeError, ValueError):
                return
            if 0 < value <= PLAYBACK_SPEED_MAX:
                self.settings.speed = value

    @property
    def native_value(self) -> float:
        return self.settings.speed

    async def async_set_native_value(self, value: float) -> None:
        if not (0 < value <= PLAYBACK_SPEED_MAX):
            raise HomeAssistantError(
                f"Playback speed must be > 0 and <= {PLAYBACK_SPEED_MAX:g}"
            )
        self.settings.speed = float(value)
        self.async_write_ha_state()
