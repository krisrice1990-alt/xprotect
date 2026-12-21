"""Camera entity: live WebRTC video (audio where the gateway supports it).

Milestone's gateway is the WebRTC offerer (POST session returns
offerSDP; the client PATCHes answerSDP). Home Assistant's frontend is
also the offerer. The bridge in protocol.sdp_answer_from_offer answers
both sides with the real peer's parameters. Unproven until tested on
a real XProtect system with an H.264 camera. Still image uses the
JpegGetLive task (2025 R1+); older gateways return no still.
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

from homeassistant.components.camera import (
    Camera,
    CameraEntityFeature,
    WebRTCAnswer,
    WebRTCCandidate,
    WebRTCError,
    WebRTCSendMessage,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .api import XProtectError
from .coordinator import XProtectCoordinator
from .entity import camera_device_info
from .protocol import Camera as XProtectCameraInfo
from .protocol import sdp_answer_from_offer

try:  # Current HA core location for the candidate type.
    from webrtc_models import RTCIceCandidateInit
except ImportError:  # pragma: no cover - older HA
    from homeassistant.components.camera import RTCIceCandidateInit  # type: ignore

_LOGGER = logging.getLogger(__name__)
_CANDIDATE_POLL_SECONDS = 0.5
_CANDIDATE_POLL_LIMIT = 120  # ~60 s of trickle polling per session


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    coordinator: XProtectCoordinator = entry.runtime_data
    known: set[str] = set()

    def _add_new() -> None:
        entities = []
        for camera in (coordinator.data or {}).values():
            if camera.id not in known:
                known.add(camera.id)
                entities.append(XProtectWebRTCCamera(coordinator, entry, camera))
        if entities:
            async_add_entities(entities)

    _add_new()
    entry.async_on_unload(coordinator.add_listener(_add_new))


class _Session:
    def __init__(self) -> None:
        self.gateway_session_id: str | None = None
        self.pending_candidates: list[str] = []
        self.poll_task: asyncio.Task | None = None
        self.seen_candidates: set[str] = set()
        self.closed = False


class XProtectWebRTCCamera(Camera):
    _attr_has_entity_name = True
    _attr_name = None
    _attr_supported_features = CameraEntityFeature.STREAM

    def __init__(
        self,
        coordinator: XProtectCoordinator,
        entry: ConfigEntry,
        camera: XProtectCameraInfo,
    ) -> None:
        super().__init__()
        self.coordinator = coordinator
        self._entry = entry
        self._camera_id = camera.id
        self._camera_name = camera.name
        self._camera_model = camera.model
        self._system_id = coordinator.system_id
        self._attr_unique_id = f"{self._system_id}_{camera.id}_camera"
        self._sessions: dict[str, _Session] = {}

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

    async def async_camera_image(
        self, width: int | None = None, height: int | None = None
    ) -> bytes | None:
        return await self.coordinator.client.async_camera_snapshot(
            self._camera_id, width=width, height=height
        )

    async def async_handle_async_webrtc_offer(
        self, offer_sdp: str, session_id: str, send_message: WebRTCSendMessage
    ) -> None:
        # Register before the first await: frontend candidates can
        # arrive before this handler finishes.
        session = _Session()
        self._sessions[session_id] = session
        client = self.coordinator.client
        try:
            gateway_session_id, gateway_offer = (
                await client.async_webrtc_create_session(
                    self._camera_id, include_audio=True
                )
            )
            session.gateway_session_id = gateway_session_id
            # Answer Milestone with the frontend's parameters...
            answer_to_gateway = sdp_answer_from_offer(
                offer_sdp, gateway_offer, setup="passive"
            )
            await client.async_webrtc_send_answer(
                gateway_session_id, answer_to_gateway
            )
            if session.pending_candidates:
                await client.async_webrtc_send_candidates(
                    gateway_session_id, session.pending_candidates
                )
                session.pending_candidates = []
            # ...and answer the frontend with Milestone's parameters.
            answer_to_frontend = sdp_answer_from_offer(
                gateway_offer, offer_sdp, setup="active"
            )
            send_message(WebRTCAnswer(answer_to_frontend))
        except (XProtectError, ValueError) as err:
            _LOGGER.debug("WebRTC session failed: %s", err)
            send_message(
                WebRTCError("xprotect_webrtc_failed", str(err))
            )
            self._sessions.pop(session_id, None)
            return
        session.poll_task = asyncio.create_task(
            self._poll_candidates(session_id, session, send_message)
        )

    async def _poll_candidates(
        self, session_id: str, session: _Session, send_message: WebRTCSendMessage
    ) -> None:
        client = self.coordinator.client
        for _ in range(_CANDIDATE_POLL_LIMIT):
            if session.closed or session.gateway_session_id is None:
                return
            try:
                candidates = await client.async_webrtc_get_candidates(
                    session.gateway_session_id
                )
            except XProtectError as err:
                _LOGGER.debug("WebRTC candidate poll failed: %s", err)
                return
            for raw in candidates:
                if raw in session.seen_candidates:
                    continue
                session.seen_candidates.add(raw)
                candidate, m_line_index = _parse_candidate(raw)
                if candidate:
                    send_message(
                        WebRTCCandidate(
                            RTCIceCandidateInit(
                                candidate, sdp_m_line_index=m_line_index
                            )
                        )
                    )
            await asyncio.sleep(_CANDIDATE_POLL_SECONDS)

    async def async_on_webrtc_candidate(
        self, session_id: str, candidate: Any
    ) -> None:
        session = self._sessions.get(session_id)
        if session is None:
            return
        raw = getattr(candidate, "candidate", None)
        if not raw:
            return
        payload = json.dumps(
            {
                "candidate": raw,
                "sdpMid": getattr(candidate, "sdp_mid", None),
                "sdpMLineIndex": getattr(candidate, "sdp_m_line_index", None),
            }
        )
        if session.gateway_session_id is None:
            session.pending_candidates.append(payload)
            return
        try:
            await self.coordinator.client.async_webrtc_send_candidates(
                session.gateway_session_id, [payload]
            )
        except XProtectError as err:
            _LOGGER.debug("WebRTC candidate send failed: %s", err)

    @callback
    def close_webrtc_session(self, session_id: str) -> None:
        session = self._sessions.pop(session_id, None)
        if session is None:
            return
        session.closed = True
        if session.poll_task and not session.poll_task.done():
            session.poll_task.cancel()
        # No DELETE endpoint on the gateway; closing the peer
        # connection (frontend side) ends the gateway session.


def _parse_candidate(raw: str) -> tuple[str | None, int | None]:
    """Gateway candidates are JSON strings or plain candidate lines."""
    text = raw.strip()
    if text.startswith("{"):
        try:
            data = json.loads(text)
        except ValueError:
            return None, None
        candidate = data.get("candidate")
        index = data.get("sdpMLineIndex")
        return (str(candidate) if candidate else None), (
            index if isinstance(index, int) else None
        )
    if text.startswith("candidate:"):
        return text, 0
    return None, None
