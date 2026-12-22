"""Binary sensors: motion, communication, alarm, inputs, system."""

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

from .const import DEVICE_RESOURCE_TYPES, DOMAIN
from .coordinator import XProtectCoordinator
from .entity import XProtectDeviceEntity, XProtectEntity, system_device_info
from .protocol import Camera, Device

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    coordinator: XProtectCoordinator = entry.runtime_data
    known: set[str] = set()
    known_alarm: set[str] = set()
    known_device: set[tuple[str, str]] = set()
    system_added = False

    def _add_new() -> None:
        nonlocal system_added
        entities: list[BinarySensorEntity] = []
        if not system_added:
            system_added = True
            entities.append(XProtectGatewayOnlineSensor(coordinator, entry))
        for camera in (coordinator.data or {}).values():
            if camera.id not in known:
                known.add(camera.id)
                entities.append(XProtectMotionSensor(coordinator, entry, camera))
                entities.append(XProtectOnlineSensor(coordinator, entry, camera))
                entities.append(XProtectCameraEnabledSensor(coordinator, entry, camera))
                entities.append(XProtectRecordingSensor(coordinator, entry, camera))
            # Alarm entities are tracked separately so support appearing
            # after first setup still creates them for known cameras.
            if coordinator.alarms_supported and camera.id not in known_alarm:
                known_alarm.add(camera.id)
                entities.append(XProtectAlarmSensor(coordinator, entry, camera))
        for resource in DEVICE_RESOURCE_TYPES:
            if resource == "cameras":
                continue
            for device in coordinator.devices.get(resource, {}).values():
                key = (resource, device.id)
                if key in known_device:
                    continue
                known_device.add(key)
                entities.append(
                    XProtectDeviceOnlineSensor(coordinator, entry, device)
                )
                entities.append(
                    XProtectDeviceEnabledSensor(coordinator, entry, device)
                )
                if resource == "inputs":
                    entities.append(
                        XProtectInputSensor(coordinator, entry, device)
                    )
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
        self._system_id = coordinator.system_id
        self._attr_unique_id = f"{self._system_id}_{camera.id}_{self._suffix}"
        self._camera_name = camera.name
        self._camera_model = camera.model

    _suffix = "base"

    @property
    def _camera(self) -> Camera | None:
        return (self.coordinator.data or {}).get(self._camera_id)

    @property
    def device_info(self) -> DeviceInfo:
        camera = self._camera
        return DeviceInfo(
            identifiers={(DOMAIN, f"{self._system_id}_{self._camera_id}")},
            name=camera.name if camera else self._camera_name,
            manufacturer="Milestone XProtect",
            model=camera.model if camera else self._camera_model,
            via_device=(DOMAIN, self._system_id),
        )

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
    _attr_translation_key = "motion"
    _attr_device_class = BinarySensorDeviceClass.MOTION

    @property
    def device_info(self) -> DeviceInfo:
        camera = self._camera
        return DeviceInfo(
            identifiers={(DOMAIN, f"{self._system_id}_{self._camera_id}")},
            name=camera.name if camera else self._camera_name,
            manufacturer="Milestone XProtect",
            model=camera.model if camera else self._camera_model,
            via_device=(DOMAIN, self._system_id),
        )

    @property
    def available(self) -> bool:
        return super().available and self.coordinator.ws_connected

    @property
    def is_on(self) -> bool | None:
        state = self._state
        return state.motion if state else None


class XProtectOnlineSensor(_Base):
    _suffix = "online"
    _attr_translation_key = "communication"
    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY

    @property
    def device_info(self) -> DeviceInfo:
        camera = self._camera
        return DeviceInfo(
            identifiers={(DOMAIN, f"{self._system_id}_{self._camera_id}")},
            name=camera.name if camera else self._camera_name,
            manufacturer="Milestone XProtect",
            model=camera.model if camera else self._camera_model,
            via_device=(DOMAIN, self._system_id),
        )

    @property
    def available(self) -> bool:
        return super().available and self.coordinator.ws_connected

    @property
    def is_on(self) -> bool | None:
        state = self._state
        return state.online if state else None


class XProtectAlarmSensor(_Base):
    _suffix = "alarm"
    _attr_translation_key = "alarm"
    _attr_device_class = BinarySensorDeviceClass.PROBLEM

    @property
    def available(self) -> bool:
        # Unavailable when Alarm Manager support disappears or the
        # alarms endpoint errors; never a stale alarm state.
        return (
            super().available
            and self.coordinator.alarms_supported is True
            and self.coordinator.alarms_error is None
        )

    @property
    def is_on(self) -> bool | None:
        state = self._state
        return state.alarm if state else None


class XProtectCameraEnabledSensor(_Base):
    _suffix = "enabled"
    _attr_translation_key = "enabled"

    @property
    def is_on(self) -> bool | None:
        camera = self._camera
        return camera.enabled if camera else None


class XProtectRecordingSensor(_Base):
    _suffix = "recording"
    _attr_translation_key = "recording"

    @property
    def available(self) -> bool:
        return super().available and self.coordinator.ws_connected

    @property
    def is_on(self) -> bool | None:
        state = self.coordinator.tracker.device_state("cameras", self._camera_id)
        return state.recording if state else None


class XProtectGatewayOnlineSensor(XProtectEntity, BinarySensorEntity):
    """System device: API Gateway answered the last poll."""

    _attr_translation_key = "gateway_online"
    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY

    def __init__(self, coordinator: XProtectCoordinator, entry: ConfigEntry) -> None:
        super().__init__(coordinator, entry)
        self._attr_unique_id = f"{self._system_id}_gateway_online"

    @property
    def device_info(self) -> DeviceInfo:
        return system_device_info(self.coordinator, self._entry)

    @property
    def available(self) -> bool:
        return True

    @property
    def is_on(self) -> bool | None:
        return self.coordinator.gateway_online


class XProtectDeviceOnlineSensor(XProtectDeviceEntity, BinarySensorEntity):
    _suffix = "online"
    _attr_translation_key = "communication"
    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY

    @property
    def available(self) -> bool:
        return super().available and self.coordinator.ws_connected

    @property
    def is_on(self) -> bool | None:
        state = self._state
        return state.online if state else None


class XProtectDeviceEnabledSensor(XProtectDeviceEntity, BinarySensorEntity):
    _suffix = "enabled"
    _attr_translation_key = "enabled"

    @property
    def is_on(self) -> bool | None:
        device = self._device
        return device.enabled if device else None


class XProtectInputSensor(XProtectDeviceEntity, BinarySensorEntity):
    _suffix = "input"
    _attr_translation_key = "input"

    @property
    def available(self) -> bool:
        return super().available and self.coordinator.ws_connected

    @property
    def is_on(self) -> bool | None:
        state = self._state
        return state.active if state else None
