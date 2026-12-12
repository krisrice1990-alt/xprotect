"""Binary sensors: motion, communication, alarm (where supported)."""

from __future__ import annotations

import logging

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import XProtectCoordinator
from .protocol import Camera

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    coordinator: XProtectCoordinator = hass.data[DOMAIN][entry.entry_id]
    known: set[str] = set()

    def _add_new() -> None:
        entities: list[BinarySensorEntity] = []
        for camera in (coordinator.data or {}).values():
            if camera.id in known:
                continue
            known.add(camera.id)
            entities.append(XProtectMotionSensor(coordinator, entry, camera))
            entities.append(XProtectOnlineSensor(coordinator, entry, camera))
            if coordinator.alarms_supported:
                entities.append(XProtectAlarmSensor(coordinator, entry, camera))
        if entities:
            _LOGGER.debug("Adding %d XProtect entities", len(entities))
            async_add_entities(entities)

    _add_new()
    entry.async_on_unload(coordinator.add_listener(_add_new))


class _Base(CoordinatorEntity[XProtectCoordinator], BinarySensorEntity):
    _attr_has_entity_name = True

    def __init__(
        self, coordinator: XProtectCoordinator, entry: ConfigEntry, camera: Camera
    ) -> None:
        super().__init__(coordinator)
        self._entry = entry
        self._camera_id = camera.id
        self._attr_unique_id = f"{entry.entry_id}_{camera.id}_{self._suffix}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, f"{entry.entry_id}_{camera.id}")},
            name=camera.name,
            manufacturer="Milestone XProtect",
            model=camera.model,
            via_device=(DOMAIN, entry.entry_id),
        )

    _suffix = "base"

    @property
    def _camera(self) -> Camera | None:
        return (self.coordinator.data or {}).get(self._camera_id)

    @property
    def available(self) -> bool:
        # Camera gone from config, or polling failing: unavailable,
        # never a fake state. Websocket-only sensors also need the
        # event connection for a truthful value.
        if self._camera is None or not self.coordinator.last_update_success:
            return False
        return True

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(
            self.coordinator.add_listener(self.async_write_ha_state)
        )

    @property
    def _state(self):
        return self.coordinator.tracker.cameras.get(self._camera_id)


class XProtectMotionSensor(_Base):
    _suffix = "motion"
    _attr_name = "Motion"
    _attr_device_class = BinarySensorDeviceClass.MOTION

    @property
    def available(self) -> bool:
        return super().available and self.coordinator.ws_connected

    @property
    def is_on(self) -> bool | None:
        state = self._state
        return state.motion if state else None


class XProtectOnlineSensor(_Base):
    _suffix = "online"
    _attr_name = "Communication"
    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY

    @property
    def available(self) -> bool:
        return super().available and self.coordinator.ws_connected

    @property
    def is_on(self) -> bool | None:
        state = self._state
        return state.online if state else None


class XProtectAlarmSensor(_Base):
    _suffix = "alarm"
    _attr_name = "Alarm"
    _attr_device_class = BinarySensorDeviceClass.PROBLEM

    @property
    def is_on(self) -> bool | None:
        state = self._state
        return state.alarm if state else None
