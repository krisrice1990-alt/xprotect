"""Coordinator: camera discovery polling + Event/State websocket."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from datetime import timedelta
from typing import Any, Callable

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import XProtectAuthError, XProtectClient, XProtectError, XProtectGatewayError, async_websocket_handshake
from .const import (
    CONF_SYSTEM_ID,
    DOMAIN,
    EVENT_TYPE,
    WS_RECONNECT_MAX,
    WS_RECONNECT_MIN,
    WS_STABLE_SECONDS,
)
from .protocol import (
    Camera,
    EventDeduper,
    ReconnectPolicy,
    StateTracker,
    command_error,
    extract_events,
    scrub,
    system_identity,
)

_LOGGER = logging.getLogger(__name__)


class XProtectCoordinator(DataUpdateCoordinator[dict[str, Camera]]):
    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        client: XProtectClient,
        session: Any,
        *,
        scan_interval: int,
        motion_off_delay: int,
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            name=f"{DOMAIN} {entry.title}",
            update_interval=timedelta(seconds=scan_interval),
            config_entry=entry,
        )
        self.entry = entry
        self.client = client
        self._session = session
        self.tracker = StateTracker(motion_off_delay=float(motion_off_delay))
        self.event_types: dict[str, dict[str, str]] = {}
        self.system_id = (
            entry.data.get(CONF_SYSTEM_ID)
            or entry.unique_id
            or system_identity(None, client.host)
        )
        self.alarms_supported: bool | None = None
        self.alarms_error: str | None = None
        self.alarms_last_success: float | None = None
        self.degraded: list[str] = []
        self.ws_connected = False
        self.last_error: str | None = None
        self.last_event_at: float | None = None
        self._ws_task: asyncio.Task | None = None
        self._session_id = ""
        self._deduper = EventDeduper()
        self._command_id = 0
        self._ws_connected_at: float | None = None
        self._reconnect = ReconnectPolicy(
            WS_RECONNECT_MIN, WS_RECONNECT_MAX, WS_STABLE_SECONDS
        )
        self._motion_timer: asyncio.TimerHandle | None = None
        self._listeners: list[Callable[[], None]] = []

    # -- entity listeners ----------------------------------------------
    def add_listener(self, callback: Callable[[], None]) -> Callable[[], None]:
        self._listeners.append(callback)

        def _remove() -> None:
            if callback in self._listeners:
                self._listeners.remove(callback)

        return _remove

    def _notify(self) -> None:
        for callback in list(self._listeners):
            callback()

    # -- polling: cameras + alarms --------------------------------------
    async def _async_update_data(self) -> dict[str, Camera]:
        try:
            cameras = await self.client.async_cameras()
            enabled = [cam for cam in cameras if cam.enabled]
            if not enabled:
                raise XProtectGatewayError(
                    "no enabled cameras are visible to this user"
                )
            self.event_types = await self.client.async_event_types()
            kinds = {v["kind"] for v in self.event_types.values()}
            if not self.event_types or "motion_started" not in kinds:
                raise XProtectGatewayError(
                    "eventTypes did not include a Motion Started type"
                )
            supported, counts = await self.client.async_alarm_counts()
            self.alarms_supported = supported
            self.alarms_error = self.client.last_alarm_error
            self.degraded = ["alarms_error"] if supported is None else []
            if supported:
                self.tracker.set_alarm_counts(counts)
                self.alarms_last_success = time.monotonic()
        except XProtectAuthError as err:
            self.last_error = scrub(str(err), self.client.secrets)
            raise ConfigEntryAuthFailed(self.last_error) from err
        except XProtectError as err:
            self.last_error = scrub(str(err), self.client.secrets)
            raise UpdateFailed(self.last_error) from err
        self.last_error = None
        result = {cam.id: cam for cam in enabled}
        _LOGGER.debug(
            "Camera refresh: %d enabled cameras, alarms_supported=%s",
            len(result),
            self.alarms_supported,
        )
        # Publish before notifying so dynamic-entity listeners see the
        # new camera/alarm state in this same poll, not the next one.
        self.data = result
        self._notify()
        return result

    # -- websocket -------------------------------------------------------
    def start_websocket(self) -> None:
        if self._ws_task is None or self._ws_task.done():
            self._ws_task = self.hass.async_create_background_task(
                self._websocket_loop(), f"{DOMAIN} websocket {self.entry.entry_id}"
            )

    async def async_stop(self) -> None:
        if self._motion_timer:
            self._motion_timer.cancel()
            self._motion_timer = None
        if self._ws_task and not self._ws_task.done():
            self._ws_task.cancel()
            try:
                await self._ws_task
            except asyncio.CancelledError:
                pass
        self.ws_connected = False

    def _next_command_id(self) -> int:
        self._command_id += 1
        return self._command_id

    async def _websocket_loop(self) -> None:
        while True:
            self._ws_connected_at = None
            try:
                await self._websocket_once()
            except asyncio.CancelledError:
                raise
            except XProtectAuthError as err:
                self.ws_connected = False
                self.last_error = scrub(str(err), self.client.secrets)
                self._notify()
                self.entry.async_start_reauth(self.hass)
                return
            except Exception as err:  # reconnect on anything
                self.last_error = scrub(
                    f"websocket: {type(err).__name__}: {err}", self.client.secrets
                )
                _LOGGER.debug(
                    "Websocket dropped (%s); will reconnect",
                    type(err).__name__,
                )
            finally:
                if self.ws_connected:
                    self.ws_connected = False
                    self._notify()
            duration = (
                time.monotonic() - self._ws_connected_at
                if self._ws_connected_at is not None
                else 0.0
            )
            delay = self._reconnect.delay_after_disconnect(duration)
            _LOGGER.debug(
                "Websocket reconnect in %.0f s (attempt %d)",
                delay,
                self._reconnect.attempt,
            )
            await asyncio.sleep(delay)

    async def _websocket_once(self) -> float | None:
        """One connection; returns monotonic time it became connected."""
        token = await self.client.async_token()
        connected_at: float | None = None
        self._ws_connected_at = None
        async with self._session.ws_connect(
            self.client.ws_url,
            headers={"Authorization": f"Bearer {token}"},
            ssl=self.client.ssl_option,
            heartbeat=30,
        ) as ws:
            result = await async_websocket_handshake(
                ws,
                event_types=self.event_types,
                session_id=self._session_id,
                last_event_id=self._deduper.last_event_id,
                command_id_start=self._command_id,
            )
            self._session_id = result["session_id"]
            self._command_id = result["command_id"]
            # Truthful connected: only after session + subscription ACKs.
            self.ws_connected = True
            connected_at = time.monotonic()
            self._ws_connected_at = connected_at
            self.last_error = None
            _LOGGER.debug(
                "Websocket connected (resume session=%s)",
                "yes" if self._session_id else "no",
            )
            self._notify()
            for payload in result["buffered"]:
                self._handle_message(payload)
            async for msg in ws:
                if msg.type.name in ("CLOSE", "CLOSED", "ERROR"):
                    break
                if msg.type.name not in ("TEXT", "BINARY"):
                    continue
                try:
                    payload = json.loads(msg.data)
                except (TypeError, ValueError):
                    continue
                self._handle_message(payload)
        return connected_at

    def _handle_message(self, payload: Any) -> None:
        if isinstance(payload, dict):
            session_id = payload.get("sessionId")
            if session_id:
                self._session_id = str(session_id)
            if "commandId" in payload or "status" in payload:
                error = command_error(payload)
                if error:
                    raise XProtectGatewayError(error)
        events = extract_events(payload, self.event_types)
        if not events:
            return
        now = time.monotonic()
        changed = False
        for event in events:
            if not self._deduper.accept(event):
                continue
            self.last_event_at = now
            if self.tracker.apply(event, now):
                changed = True
            _LOGGER.debug(
                "Event kind=%s type=%s source=%s",
                event.kind,
                event.type_name or event.type_id,
                event.resource_type,
            )
            self.hass.bus.async_fire(
                EVENT_TYPE, event.as_bus_payload(self.entry.entry_id)
            )
        if changed:
            self._notify()
        self._schedule_motion_expiry()

    def _schedule_motion_expiry(self) -> None:
        if self._motion_timer:
            self._motion_timer.cancel()
            self._motion_timer = None
        deadlines = [
            s.motion_until
            for s in self.tracker.cameras.values()
            if s.motion and s.motion_until is not None
        ]
        if not deadlines:
            return
        delay = max(0.1, min(deadlines) - time.monotonic())

        def _expire() -> None:
            self._motion_timer = None
            if self.tracker.expire_motion(time.monotonic()):
                self._notify()
            self._schedule_motion_expiry()

        self._motion_timer = self.hass.loop.call_later(delay, _expire)

    # -- diagnostics -----------------------------------------------------
    def debug_snapshot(self) -> dict[str, Any]:
        cameras = self.data or {}
        return {
            "camera_count": len(cameras),
            "cameras": [
                {
                    "camera_id": cam.id,
                    "name": cam.name,
                    "enabled": cam.enabled,
                    "model": cam.model,
                    "motion": self.tracker.cameras.get(cam.id).motion
                    if cam.id in self.tracker.cameras
                    else None,
                    "online": self.tracker.cameras.get(cam.id).online
                    if cam.id in self.tracker.cameras
                    else None,
                    "alarm": self.tracker.cameras.get(cam.id).alarm
                    if cam.id in self.tracker.cameras
                    else None,
                }
                for cam in cameras.values()
            ],
            "alarms_supported": self.alarms_supported,
            "alarms_error": scrub(self.alarms_error, self.client.secrets),
            "degraded": list(self.degraded),
            "event_type_count": len(self.event_types),
            "websocket_connected": self.ws_connected,
            "last_error": scrub(self.last_error, self.client.secrets),
        }
