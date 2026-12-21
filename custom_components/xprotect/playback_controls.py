"""Shared base for per-camera recorded-playback control entities.

Settings live on the coordinator and are read when the playback
camera entity opens its WebRTC session. Changing a control does not
seek an open stream: the gateway has no mid-session seek or speed
change, so reopen the playback entity to apply new settings.
"""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.restore_state import RestoreEntity

from .coordinator import XProtectCoordinator
from .entity import XProtectEntity, camera_device_info
from .protocol import Camera as XProtectCameraInfo
from .protocol import PlaybackSettings


class XProtectPlaybackControl(XProtectEntity, RestoreEntity):
    _suffix = "playback_control"
    _attr_entity_registry_enabled_default = False

    def __init__(
        self,
        coordinator: XProtectCoordinator,
        entry: ConfigEntry,
        camera: XProtectCameraInfo,
    ) -> None:
        super().__init__(coordinator, entry)
        self._camera_id = camera.id
        self._camera_name = camera.name
        self._camera_model = camera.model
        self._attr_unique_id = (
            f"{self._system_id}_{camera.id}_{self._suffix}"
        )

    @property
    def settings(self) -> PlaybackSettings:
        return self.coordinator.playback_settings(self._camera_id)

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
