"""Datetime: recorded-playback start time per camera.

Applies when the playback camera entity is opened. Empty means one
hour before opening. The gateway cannot seek mid-session.
"""

from __future__ import annotations

from datetime import datetime

from homeassistant.components.datetime import DateTimeEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.util import dt as dt_util

from .coordinator import XProtectCoordinator
from .playback_controls import XProtectPlaybackControl
from .protocol import parse_playback_start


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
                    XProtectPlaybackStart(coordinator, entry, camera)
                )
        if entities:
            async_add_entities(entities)

    _add_new()
    entry.async_on_unload(coordinator.add_listener(_add_new))


class XProtectPlaybackStart(XProtectPlaybackControl, DateTimeEntity):
    _suffix = "playback_start"
    _attr_name = "Playback start (applies on open)"
    _attr_icon = "mdi:history"

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        last = await self.async_get_last_state()
        if last is not None and last.state not in (None, "unknown", "unavailable"):
            parsed = dt_util.parse_datetime(str(last.state))
            if parsed is not None:
                self.settings.start_iso = parse_playback_start(parsed)

    @property
    def native_value(self) -> datetime | None:
        if not self.settings.start_iso:
            return None
        return dt_util.parse_datetime(self.settings.start_iso)

    async def async_set_value(self, value: datetime) -> None:
        self.settings.start_iso = parse_playback_start(value)
        self.async_write_ha_state()
