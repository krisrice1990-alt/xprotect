"""Buttons: outputs, user-defined events, PTZ move steps."""

from __future__ import annotations

import logging

from homeassistant.components.button import ButtonEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .api import XProtectError
from .coordinator import XProtectCoordinator
from .entity import (
    XProtectDeviceEntity,
    XProtectEntity,
    camera_device_info,
    system_device_info,
)
from .protocol import Camera as XProtectCameraInfo
from .protocol import ptz_move_message

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    coordinator: XProtectCoordinator = entry.runtime_data
    known_outputs: set[str] = set()
    known_events: set[str] = set()
    known_cameras: set[str] = set()

    def _add_new() -> None:
        entities: list[ButtonEntity] = []
        for device in coordinator.devices.get("outputs", {}).values():
            if device.id not in known_outputs:
                known_outputs.add(device.id)
                entities.append(
                    XProtectOutputTriggerButton(coordinator, entry, device)
                )
        for event in coordinator.user_defined_events:
            if event["id"] not in known_events:
                known_events.add(event["id"])
                entities.append(
                    XProtectUserDefinedEventButton(coordinator, entry, event)
                )
        for camera in (coordinator.data or {}).values():
            if camera.id not in known_cameras:
                known_cameras.add(camera.id)
                entities.extend(
                    XProtectPtzMoveButton(coordinator, entry, camera, direction)
                    for direction, _label in PTZ_BUTTONS
                )
        if entities:
            async_add_entities(entities)

    _add_new()
    entry.async_on_unload(coordinator.add_listener(_add_new))


class XProtectOutputTriggerButton(XProtectDeviceEntity, ButtonEntity):
    _suffix = "trigger"
    _attr_translation_key = "trigger"

    async def async_press(self) -> None:
        try:
            await self.coordinator.client.async_output_task(
                self._device_id, "Trigger"
            )
        except XProtectError as err:
            raise HomeAssistantError(str(err)) from err


class XProtectUserDefinedEventButton(XProtectEntity, ButtonEntity):
    """One button per user-defined event, on the system device."""

    def __init__(
        self,
        coordinator: XProtectCoordinator,
        entry: ConfigEntry,
        event: dict[str, str],
    ) -> None:
        super().__init__(coordinator, entry)
        self._event_id = event["id"]
        self._attr_name = event["name"]
        self._attr_unique_id = f"{self._system_id}_user_defined_event_{event['id']}"

    @property
    def device_info(self) -> DeviceInfo:
        return system_device_info(self.coordinator, self._entry)

    @property
    def available(self) -> bool:
        return self.coordinator.last_update_success and any(
            event["id"] == self._event_id
            for event in self.coordinator.user_defined_events
        )

    async def async_press(self) -> None:
        try:
            await self.coordinator.client.async_trigger_event(self._event_id)
        except XProtectError as err:
            raise HomeAssistantError(str(err)) from err


PTZ_BUTTONS = (
    ("up", "PTZ up"),
    ("down", "PTZ down"),
    ("left", "PTZ left"),
    ("right", "PTZ right"),
    ("zoomIn", "PTZ zoom in"),
    ("zoomOut", "PTZ zoom out"),
    ("home", "PTZ home"),
)


class XProtectPtzMoveButton(XProtectEntity, ButtonEntity):
    """One PTZ move step (data channel, 2025 R1+). Disabled by default."""

    _attr_entity_registry_enabled_default = False

    def __init__(
        self,
        coordinator: XProtectCoordinator,
        entry: ConfigEntry,
        camera: XProtectCameraInfo,
        direction: str,
    ) -> None:
        super().__init__(coordinator, entry)
        self._camera_id = camera.id
        self._camera_name = camera.name
        self._camera_model = camera.model
        self._direction = direction
        self._attr_translation_key = {
            "up": "ptz_up",
            "down": "ptz_down",
            "left": "ptz_left",
            "right": "ptz_right",
            "zoomIn": "ptz_zoom_in",
            "zoomOut": "ptz_zoom_out",
            "home": "ptz_home",
        }[direction]
        self._attr_unique_id = (
            f"{self._system_id}_{camera.id}_ptz_{direction}"
        )

    @property
    def device_info(self) -> DeviceInfo:
        camera = (self.coordinator.data or {}).get(self._camera_id)
        return camera_device_info(
            self.coordinator,
            self._camera_id,
            camera.name if camera else self._camera_name,
            camera.model if camera else self._camera_model,
        )

    @property
    def available(self) -> bool:
        return (
            self.coordinator.last_update_success
            and self._camera_id in (self.coordinator.data or {})
        )

    async def async_press(self) -> None:
        try:
            await self.coordinator.ptz_manager.async_move_step(
                self._camera_id, ptz_move_message(self._direction)
            )
        except XProtectError as err:
            raise HomeAssistantError(str(err)) from err
