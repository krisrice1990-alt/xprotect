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
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import XProtectClient, XProtectError
from .const import (
    DOMAIN,
    EVENT_TYPE,
    WS_RECONNECT_MAX,
    WS_RECONNECT_MIN,
)
from .protocol import (
    Camera,
    StateTracker,
    backoff_delay,
    extract_events,
    scrub,
    subscription_filters,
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
        )
        self.entry = entry
        self.client = client
        self._session = session
        self.tracker = StateTracker(motion_off_delay=float(motion_off_delay))
        self.event_types: dict[str, dict[str, str]] = {}
        self.alarms_supported: bool | None = None
        self.ws_connected = False
        self.last_error: str | None = None
        self.last_event_at: float | None = None
        self._ws_task: asyncio.Task | None = None
        self._session_id = ""
        self._last_event_id = ""
        self._command_id = 0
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
            if not self.event_types:
                self.event_types = await self.client.async_event_types()
                kinds = {v["kind"] for v in self.event_types.values()}
                _LOGGER.debug(
                    "Discovered %d event types, kinds present: %s",
                    len(self.event_types),
                    sorted(kinds),
                )
            supported, counts = await self.client.async_alarm_counts()
            self.alarms_supported = supported
            if supported:
                self.tracker.set_alarm_counts(counts)
        except XProtectError as err:
            self.last_error = scrub(str(err), [self.client.host])
            raise UpdateFailed(self.last_error) from err
        self.last_error = None
        result = {cam.id: cam for cam in cameras}
        _LOGGER.debug(
            "Camera refresh: %d cameras, alarms_supported=%s",
            len(result),
            self.alarms_supported,
        )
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
        attempt = 0
        while True:
            try:
                await self._websocket_once()
                attempt = 0
            except asyncio.CancelledError:
                raise
            except Exception as err:  # reconnect on anything
                attempt += 1
                delay = backoff_delay(attempt, WS_RECONNECT_MIN, WS_RECONNECT_MAX)
                self.last_error = scrub(
                    f"websocket: {type(err).__name__}: {err}", [self.client.host]
                )
                _LOGGER.debug(
                    "Websocket dropped (%s); reconnect in %.0f s (attempt %d)",
                    type(err).__name__,
                    delay,
                    attempt,
                )
                await asyncio.sleep(delay)
            finally:
                if self.ws_connected:
                    self.ws_connected = False
                    self._notify()

    async def _websocket_once(self) -> None:
        token = await self.client.async_token()
        ssl = self.client.verify_ssl if self.client.use_ssl else False
        async with self._session.ws_connect(
            self.client.ws_url,
            headers={"Authorization": f"Bearer {token}"},
            ssl=ssl,
            heartbeat=30,
        ) as ws:
            # Authenticate command as well as header: samples use either,
            # both together is accepted and covers header-stripping proxies.
            await ws.send_json(
                {
                    "command": "authenticate",
                    "commandId": self._next_command_id(),
                    "token": token,
                }
            )
            await ws.send_json(
                {
                    "command": "startSession",
                    "commandId": self._next_command_id(),
                    "sessionId": self._session_id,
                    "eventId": self._last_event_id,
                }
            )
            await ws.send_json(
                {
                    "command": "addSubscription",
                    "commandId": self._next_command_id(),
                    "filters": subscription_filters(self.event_types),
                }
            )
            await ws.send_json(
                {"command": "getState", "commandId": self._next_command_id()}
            )
            self.ws_connected = True
            self.last_error = None
            _LOGGER.debug(
                "Websocket connected (resume session=%s)",
                "yes" if self._session_id else "no",
            )
            self._notify()
            async for msg in ws:
                if msg.type.name not in ("TEXT", "BINARY"):
                    continue
                try:
                    payload = json.loads(msg.data)
                except (TypeError, ValueError):
                    continue
                self._handle_message(payload)

    def _handle_message(self, payload: Any) -> None:
        if isinstance(payload, dict):
            session_id = payload.get("sessionId")
            if session_id:
                # Save for resume; a resumed session replays missed events.
                self._session_id = str(session_id)
            status = payload.get("status")
            if isinstance(status, int) and status >= 400:
                _LOGGER.debug("Websocket command error status=%s", status)
        events = extract_events(payload, self.event_types)
        if not events:
            return
        now = time.monotonic()
        changed = False
        for event in events:
            if event.id:
                self._last_event_id = event.id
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
            "event_type_count": len(self.event_types),
            "websocket_connected": self.ws_connected,
            "last_error": scrub(self.last_error, [self.client.host]),
        }
