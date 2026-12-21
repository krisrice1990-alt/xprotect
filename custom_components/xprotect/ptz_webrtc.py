"""Continuous PTZ move over the WebRTC data channel (2025 R1+).

The gateway documents PTZ commands only inside a WebRTC session for
the camera being viewed, on a client-created data channel labelled
"commands" with sub-protocol "videoos-commands". Home Assistant's
frontend channel cannot be driven from the backend, so the backend
opens its own session with aiortc, accepts the video track without
decoding it, and sends the documented JSON messages.

Safety, because the gateway does not guarantee command ordering
(a delayed start can run after a stop, Milestone staff):
- every continuous move is bounded by a watchdog that sends stop
  repeatedly and closes the session;
- stop is sent three times before closing;
- one session per camera; a new start replaces the old session;
- closing/disconnect always attempts stop first.

Unproven until tested against a real 2025 R1+ gateway. aiortc is a
pinned manifest requirement; if it cannot import, PTZ move services
fail plainly and the rest of the integration keeps working.
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

from .api import XProtectClient, XProtectError
from .protocol import parse_ptz_response, unwrap_webrtc_sdp

_LOGGER = logging.getLogger(__name__)
CHANNEL_OPEN_TIMEOUT = 20.0
RESPONSE_TIMEOUT = 3.0
DEFAULT_MOVE_SECONDS = 10.0
MAX_MOVE_SECONDS = 60.0


class _PtzSession:
    def __init__(self, pc: Any, channel: Any, gateway_session_id: str) -> None:
        self.pc = pc
        self.channel = channel
        self.gateway_session_id = gateway_session_id
        self.watchdog: asyncio.Task | None = None
        self.responses: list[dict[str, Any]] = []
        self._response_event = asyncio.Event()

    def on_message(self, raw: Any) -> None:
        parsed = parse_ptz_response(raw)
        if parsed is not None:
            self.responses.append(parsed)
            self._response_event.set()

    async def wait_response(self, method: str) -> dict[str, Any] | None:
        try:
            async with asyncio.timeout(RESPONSE_TIMEOUT):
                while True:
                    for response in self.responses:
                        if response["method"] == method:
                            return response
                    self._response_event.clear()
                    await self._response_event.wait()
        except TimeoutError:
            return None

    def send(self, message: dict[str, Any]) -> None:
        self.channel.send(json.dumps(message))

    async def close(self) -> None:
        if self.watchdog and not self.watchdog.done():
            self.watchdog.cancel()
        try:
            await self.pc.close()
        except Exception:  # closing is best-effort
            _LOGGER.debug("PTZ WebRTC close failed", exc_info=True)


class PtzMoveManager:
    """One bounded PTZ data-channel session per camera."""

    def __init__(self, client: XProtectClient) -> None:
        self._client = client
        self._sessions: dict[str, _PtzSession] = {}
        self._lock = asyncio.Lock()

    async def _open(self, camera_id: str) -> _PtzSession:
        try:
            from aiortc import (
                RTCConfiguration,
                RTCIceServer,
                RTCPeerConnection,
                RTCSessionDescription,
            )
            from aiortc.sdp import candidate_from_sdp
        except ImportError as err:
            raise XProtectError(
                "PTZ move needs the aiortc package, which is not "
                "available in this Home Assistant install"
            ) from err

        session_id, offer_sdp, ice_servers = (
            await self._client.async_webrtc_create_session_full(
                camera_id, include_audio=False
            )
        )
        config = None
        if ice_servers:
            config = RTCConfiguration(
                iceServers=[
                    RTCIceServer(
                        urls=server["url"],
                        username=server.get("userName")
                        or server.get("username"),
                        credential=server.get("credential"),
                    )
                    for server in ice_servers
                    if isinstance(server, dict) and server.get("url")
                ]
            )
        pc = RTCPeerConnection(configuration=config)
        channel = pc.createDataChannel(
            "commands", protocol="videoos-commands"
        )
        session = _PtzSession(pc, channel, session_id)
        channel.on("message", session.on_message)
        opened = asyncio.Event()
        channel.on("open", opened.set)
        try:
            await pc.setRemoteDescription(
                RTCSessionDescription(
                    sdp=unwrap_webrtc_sdp(offer_sdp), type="offer"
                )
            )
            answer = await pc.createAnswer()
            await pc.setLocalDescription(answer)
            local_sdp = pc.localDescription.sdp
            await self._client.async_webrtc_send_answer(
                session_id, local_sdp
            )
            candidates = [
                line[2:]
                for line in local_sdp.replace("\r\n", "\n").split("\n")
                if line.startswith("a=candidate:")
            ]
            if candidates:
                await self._client.async_webrtc_send_candidates(
                    session_id,
                    [json.dumps({"candidate": c}) for c in candidates],
                )
            # Trickle gateway candidates in while the channel opens.
            async def _poll() -> None:
                seen: set[str] = set()
                for _ in range(60):
                    if opened.is_set():
                        return
                    try:
                        remote = (
                            await self._client.async_webrtc_get_candidates(
                                session_id
                            )
                        )
                    except XProtectError:
                        return
                    for raw in remote:
                        if raw in seen:
                            continue
                        seen.add(raw)
                        text = raw.strip()
                        if text.startswith("{"):
                            try:
                                text = str(
                                    json.loads(text).get("candidate") or ""
                                )
                            except ValueError:
                                continue
                        if text.startswith("candidate:"):
                            text = text[len("candidate:"):]
                        if not text:
                            continue
                        try:
                            await pc.addIceCandidate(
                                candidate_from_sdp(text)
                            )
                        except Exception:
                            _LOGGER.debug(
                                "PTZ ICE candidate rejected", exc_info=True
                            )
                    await asyncio.sleep(0.5)

            poll_task = asyncio.create_task(_poll())
            try:
                async with asyncio.timeout(CHANNEL_OPEN_TIMEOUT):
                    await opened.wait()
            finally:
                poll_task.cancel()
        except (XProtectError, TimeoutError) as err:
            await session.close()
            if isinstance(err, TimeoutError):
                raise XProtectError(
                    "PTZ data channel did not open (needs XProtect "
                    "2025 R1+ and a PTZ camera)"
                ) from err
            raise
        except Exception as err:
            await session.close()
            raise XProtectError(f"PTZ WebRTC session failed: {err}") from err
        return session

    async def _stop_and_close(
        self, camera_id: str, session: _PtzSession
    ) -> None:
        from .protocol import ptz_move_stop_message

        for _ in range(3):
            try:
                session.send(ptz_move_stop_message())
            except Exception:
                break
            await asyncio.sleep(0.15)
        await session.close()
        if self._sessions.get(camera_id) is session:
            del self._sessions[camera_id]

    async def async_move_start(
        self,
        camera_id: str,
        message: dict[str, Any],
        duration: float = DEFAULT_MOVE_SECONDS,
    ) -> None:
        duration = min(max(float(duration), 0.1), MAX_MOVE_SECONDS)
        async with self._lock:
            old = self._sessions.pop(camera_id, None)
            if old is not None:
                await self._stop_and_close(camera_id, old)
            session = await self._open(camera_id)
            self._sessions[camera_id] = session
            session.send(message)

            async def _watchdog() -> None:
                await asyncio.sleep(duration)
                if self._sessions.get(camera_id) is session:
                    await self._stop_and_close(camera_id, session)

            session.watchdog = asyncio.create_task(_watchdog())

    async def async_move_stop(self, camera_id: str) -> None:
        async with self._lock:
            session = self._sessions.pop(camera_id, None)
            if session is None:
                # No live session (restart, watchdog already fired):
                # still send a stop on a fresh session so a camera
                # left moving by a lost session gets told to stop.
                session = await self._open(camera_id)
            await self._stop_and_close(camera_id, session)

    async def async_move_step(
        self, camera_id: str, message: dict[str, Any]
    ) -> dict[str, Any] | None:
        async with self._lock:
            session = self._sessions.get(camera_id)
            own = session is None
            if own:
                session = await self._open(camera_id)
            try:
                session.send(message)
                return await session.wait_response(message["method"])
            finally:
                if own:
                    await session.close()

    async def async_close_all(self) -> None:
        async with self._lock:
            for camera_id, session in list(self._sessions.items()):
                await self._stop_and_close(camera_id, session)
