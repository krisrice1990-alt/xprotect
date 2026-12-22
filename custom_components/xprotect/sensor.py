"""Sensors: system open alarms + last alarm (where alarms supported)."""

from __future__ import annotations

import logging
from typing import Any

from homeassistant.components.sensor import SensorEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .coordinator import XProtectCoordinator
from .entity import XProtectEntity, system_device_info

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    coordinator: XProtectCoordinator = entry.runtime_data
    added = False

    def _add_new() -> None:
        nonlocal added
        if added or not coordinator.alarms_supported:
            return
        added = True
        async_add_entities(
            [
                XProtectOpenAlarmsSensor(coordinator, entry),
                XProtectLastAlarmSensor(coordinator, entry),
            ]
        )

    _add_new()
    entry.async_on_unload(coordinator.add_listener(_add_new))


class _SystemSensor(XProtectEntity, SensorEntity):
    @property
    def device_info(self) -> DeviceInfo:
        return system_device_info(self.coordinator, self._entry)

    @property
    def available(self) -> bool:
        return (
            self.coordinator.last_update_success
            and self.coordinator.alarms_supported is True
            and self.coordinator.alarms_error is None
        )


class XProtectOpenAlarmsSensor(_SystemSensor):
    _attr_translation_key = "open_alarms"
    _attr_native_unit_of_measurement = "alarms"

    def __init__(self, coordinator: XProtectCoordinator, entry: ConfigEntry) -> None:
        super().__init__(coordinator, entry)
        self._attr_unique_id = f"{self._system_id}_open_alarms"

    @property
    def native_value(self) -> int | None:
        return self.coordinator.open_alarms


class XProtectLastAlarmSensor(_SystemSensor):
    _attr_translation_key = "last_alarm"

    def __init__(self, coordinator: XProtectCoordinator, entry: ConfigEntry) -> None:
        super().__init__(coordinator, entry)
        self._attr_unique_id = f"{self._system_id}_last_alarm"

    @property
    def _alarm(self) -> dict[str, Any] | None:
        return self.coordinator.alarms[0] if self.coordinator.alarms else None

    @property
    def native_value(self) -> str | None:
        alarm = self._alarm
        if not alarm:
            return None
        return alarm.get("name") or alarm.get("message") or alarm["id"]

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        alarm = self._alarm
        if not alarm:
            return {}
        return {
            "alarm_id": alarm["id"],
            "message": alarm.get("message"),
            "state": alarm.get("state"),
            "priority": alarm.get("priority"),
            "time": alarm.get("time"),
            "source_id": alarm.get("source_id"),
            "assigned_to": alarm.get("assigned_to"),
        }
