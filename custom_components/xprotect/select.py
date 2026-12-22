"""Select: PTZ preset picker per camera (tap, not typing)."""

from __future__ import annotations

import logging

from homeassistant.components.select import SelectEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .api import XProtectError
from .coordinator import XProtectCoordinator
from .entity import XProtectEntity, camera_device_info
from .protocol import Camera

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    coordinator: XProtectCoordinator = entry.runtime_data
    known: set[str] = set()

    def _add_new() -> None:
        entities = []
        for camera in (coordinator.data or {}).values():
            if camera.id in known:
                continue
            if not coordinator.ptz_presets.get(camera.id):
                continue
            known.add(camera.id)
            entities.append(XProtectPtzPresetSelect(coordinator, entry, camera))
        if entities:
            async_add_entities(entities)

    _add_new()
    entry.async_on_unload(coordinator.add_listener(_add_new))


class XProtectPtzPresetSelect(XProtectEntity, SelectEntity):
    _attr_translation_key = "ptz_preset"

    def __init__(
        self,
        coordinator: XProtectCoordinator,
        entry: ConfigEntry,
        camera: Camera,
    ) -> None:
        super().__init__(coordinator, entry)
        self._camera_id = camera.id
        self._camera_name = camera.name
        self._camera_model = camera.model
        self._current: str | None = None
        self._attr_unique_id = f"{self._system_id}_{camera.id}_ptz_preset"

    @property
    def _presets(self) -> list[dict[str, str]]:
        return self.coordinator.ptz_presets.get(self._camera_id, [])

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
            and bool(self._presets)
        )

    @property
    def options(self) -> list[str]:
        return [preset["name"] for preset in self._presets]

    @property
    def current_option(self) -> str | None:
        if self._current in self.options:
            return self._current
        return None

    async def async_select_option(self, option: str) -> None:
        preset = next((p for p in self._presets if p["name"] == option), None)
        if preset is None:
            raise HomeAssistantError(f"PTZ preset {option!r} not found")
        try:
            await self.coordinator.client.async_goto_ptz_preset(
                self._camera_id, preset["id"]
            )
        except XProtectError as err:
            raise HomeAssistantError(str(err)) from err
        self._current = option
        self.async_write_ha_state()
