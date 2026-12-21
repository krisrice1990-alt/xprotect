"""Shared entity base for XProtect."""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import XProtectCoordinator
from .protocol import Device

RESOURCE_LABELS = {
    "cameras": "Camera",
    "microphones": "Microphone",
    "speakers": "Speaker",
    "metadata": "Metadata",
    "inputs": "Input",
    "outputs": "Output",
}


def system_device_info(coordinator: XProtectCoordinator, entry: ConfigEntry) -> DeviceInfo:
    return DeviceInfo(
        identifiers={(DOMAIN, coordinator.system_id)},
        name=entry.title or "XProtect",
        manufacturer="Milestone XProtect",
        model="XProtect system",
    )


def device_device_info(
    coordinator: XProtectCoordinator, device: Device
) -> DeviceInfo:
    return DeviceInfo(
        identifiers={
            (DOMAIN, f"{coordinator.system_id}_{device.resource_type}_{device.id}")
        },
        name=device.name,
        manufacturer="Milestone XProtect",
        model=device.model or RESOURCE_LABELS.get(device.resource_type),
        via_device=(DOMAIN, coordinator.system_id),
    )


def camera_device_info(coordinator: XProtectCoordinator, camera_id: str, name: str, model: str | None) -> DeviceInfo:
    # Camera device identifiers predate the generic device scheme and
    # must not change (existing installs keep their devices/history).
    return DeviceInfo(
        identifiers={(DOMAIN, f"{coordinator.system_id}_{camera_id}")},
        name=name,
        manufacturer="Milestone XProtect",
        model=model,
        via_device=(DOMAIN, coordinator.system_id),
    )


class XProtectEntity(CoordinatorEntity[XProtectCoordinator]):
    _attr_has_entity_name = True

    def __init__(self, coordinator: XProtectCoordinator, entry: ConfigEntry) -> None:
        super().__init__(coordinator)
        self._entry = entry
        self._system_id = coordinator.system_id

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(
            self.coordinator.add_listener(self.async_write_ha_state)
        )


class XProtectDeviceEntity(XProtectEntity):
    """Entity bound to one non-camera device channel."""

    _suffix = "base"

    def __init__(
        self,
        coordinator: XProtectCoordinator,
        entry: ConfigEntry,
        device: Device,
    ) -> None:
        super().__init__(coordinator, entry)
        self._resource_type = device.resource_type
        self._device_id = device.id
        self._device_name = device.name
        self._attr_unique_id = (
            f"{self._system_id}_{device.resource_type}_{device.id}_{self._suffix}"
        )

    @property
    def _device(self) -> Device | None:
        return self.coordinator.devices.get(self._resource_type, {}).get(
            self._device_id
        )

    @property
    def device_info(self) -> DeviceInfo:
        device = self._device
        if device is None:
            device = Device(
                id=self._device_id,
                name=self._device_name,
                resource_type=self._resource_type,
            )
        return device_device_info(self.coordinator, device)

    @property
    def available(self) -> bool:
        return self._device is not None and self.coordinator.last_update_success

    @property
    def extra_state_attributes(self) -> dict:
        device = self._device
        return dict(device.gis) if device and device.gis else {}

    @property
    def _state(self):
        return self.coordinator.tracker.device_state(
            self._resource_type, self._device_id
        )
