"""API Gateway client for XProtect.

Auth: OAuth2 password grant against the XProtect identity provider
(POST /idp/connect/token, client_id=GrantValidatorClient, basic user),
then Bearer token on /api/rest/v1/... calls. Tokens are cached and
refreshed before expiry, with one retry on 401. Redirects are never
followed (credentials/token must not be forwarded), and response bodies
are size-capped before JSON parsing. Credentials are never logged.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Any
from urllib.parse import quote

try:
    import aiohttp
except ImportError:  # pragma: no cover - offline tests stub the session
    aiohttp = None  # type: ignore[assignment]

try:
    from .const import DEVICE_ENDPOINTS, MAX_RESPONSE_BYTES, REQUEST_TIMEOUT, TOKEN_SAFETY_MARGIN, WS_COMMAND_TIMEOUT
    from .protocol import (
        alarm_status_kind,
        canonical_host,
        collection_items,
        command_error,
        command_response,
        normalize_id,
        parse_alarm_counts,
        parse_alarms,
        parse_devices,
        parse_named_items,
        parse_ptz_position,
        parse_user_defined_events,
        parse_cameras,
        parse_event_types,
        parse_site_id,
        parse_stream_codecs,
        subscription_filters,
        system_identity,
        url_host,
    )
except ImportError:  # pragma: no cover - standalone tests
    from const import DEVICE_ENDPOINTS, MAX_RESPONSE_BYTES, REQUEST_TIMEOUT, TOKEN_SAFETY_MARGIN, WS_COMMAND_TIMEOUT  # type: ignore
    from protocol import (  # type: ignore
        alarm_status_kind,
        canonical_host,
        collection_items,
        command_error,
        command_response,
        normalize_id,
        parse_alarm_counts,
        parse_alarms,
        parse_devices,
        parse_named_items,
        parse_ptz_position,
        parse_user_defined_events,
        parse_cameras,
        parse_event_types,
        parse_site_id,
        parse_stream_codecs,
        subscription_filters,
        system_identity,
        url_host,
    )

_LOGGER = logging.getLogger(__name__)


class XProtectError(Exception):
    """Base error."""


class XProtectConnectionError(XProtectError):
    """Server unreachable / timed out."""


class XProtectAuthError(XProtectError):
    """Credentials rejected."""


class XProtectGatewayError(XProtectError):
    """Connected, but the API Gateway API is not answering as expected."""


async def _read_json_capped(resp: Any, limit: int = MAX_RESPONSE_BYTES) -> Any:
    """Read a JSON body with a hard size cap; None for empty/invalid."""
    length = getattr(resp, "content_length", None)
    if isinstance(length, int) and length > limit:
        raise XProtectGatewayError("XProtect response was too large")
    body = b""
    content = getattr(resp, "content", None)
    if content is not None and hasattr(content, "iter_chunked"):
        async for chunk in content.iter_chunked(65536):
            body += chunk
            if len(body) > limit:
                raise XProtectGatewayError("XProtect response was too large")
    elif hasattr(resp, "read"):
        body = await resp.read()
        if len(body) > limit:
            raise XProtectGatewayError("XProtect response was too large")
    elif hasattr(resp, "json"):
        # Test doubles only; real aiohttp responses take the capped path.
        return await resp.json(content_type=None)
    if not body:
        return None
    try:
        return json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None


async def async_websocket_handshake(
    ws: Any,
    *,
    event_types: dict[str, dict[str, str]] | None = None,
    session_id: str = "",
    last_event_id: str = "",
    command_id_start: int = 0,
    timeout: float = WS_COMMAND_TIMEOUT,
) -> dict[str, Any]:
    """Sequential startSession -> addSubscription handshake.

    Returns only after both commands are acknowledged without error.
    No ``authenticate`` command is sent: Milestone added it in
    2024 R1, and the Authorization header carries the token, so older
    gateways are not sent a command they may reject. Events arriving
    during the handshake are buffered for the caller, never dropped.
    ``getState`` is sent after subscription succeeds; its reply (state
    events and/or a command response) is handled by the receive loop,
    and a command error there forces reconnect.
    """
    command_id = command_id_start
    buffered: list[Any] = []
    new_session_id = session_id

    async def _command(payload: dict[str, Any], accept_keys: tuple[str, ...]) -> dict[str, Any]:
        nonlocal command_id
        command_id += 1
        cid = command_id
        await ws.send_json({**payload, "commandId": cid})
        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise XProtectGatewayError(
                    f"websocket {payload['command']} was not acknowledged"
                )
            try:
                msg = await ws.receive(timeout=remaining)
            except asyncio.TimeoutError as err:
                raise XProtectGatewayError(
                    f"websocket {payload['command']} was not acknowledged"
                ) from err
            msg_type = getattr(getattr(msg, "type", None), "name", "")
            if msg_type in ("CLOSE", "CLOSED", "ERROR"):
                raise XProtectConnectionError("websocket closed during handshake")
            if msg_type not in ("TEXT", "BINARY", ""):
                continue
            try:
                data = json.loads(msg.data)
            except (TypeError, ValueError):
                continue
            response = command_response(data, cid)
            if response is None and isinstance(data, dict) and "commandId" not in data and "command_id" not in data and any(
                data.get(key) for key in accept_keys
            ) and "events" not in data:
                response = data
            if response is not None:
                error = command_error(response)
                if error:
                    raise XProtectGatewayError(error)
                return response
            if isinstance(data, dict) and ("commandId" in data or "status" in data):
                error = command_error(data)
                if error:
                    raise XProtectGatewayError(error)
            buffered.append(data)

    session_resp = await _command(
        {
            "command": "startSession",
            "sessionId": session_id,
            "eventId": last_event_id,
        },
        ("sessionId",),
    )
    if session_resp.get("sessionId"):
        new_session_id = str(session_resp["sessionId"])
    await _command(
        {
            "command": "addSubscription",
            "filters": subscription_filters(event_types),
        },
        ("subscriptionId",),
    )
    command_id += 1
    await ws.send_json({"command": "getState", "commandId": command_id})
    return {
        "session_id": new_session_id,
        "command_id": command_id,
        "buffered": buffered,
    }


class XProtectClient:
    def __init__(
        self,
        session: Any,
        host: str,
        port: int,
        username: str,
        password: str,
        *,
        use_ssl: bool = True,
        verify_ssl: bool = True,
        timeout: float = REQUEST_TIMEOUT,
    ) -> None:
        try:
            self.host = canonical_host(host)
        except ValueError as err:
            raise XProtectGatewayError(f"invalid host: {err}") from err
        try:
            port_int = int(port)
        except (TypeError, ValueError) as err:
            raise XProtectGatewayError("invalid port") from err
        if isinstance(port, bool) or not 1 <= port_int <= 65535:
            raise XProtectGatewayError("invalid port")
        if not isinstance(username, str) or not username.strip():
            raise XProtectGatewayError("username is required")
        if not isinstance(password, str) or not password:
            raise XProtectGatewayError("password is required")
        self._session = session
        self.port = port_int
        self._username = username
        self._password = password
        self.use_ssl = bool(use_ssl)
        self.verify_ssl = bool(verify_ssl)
        self._timeout = timeout
        self._token: str | None = None
        self._token_expiry: float = 0.0
        self._token_lock = asyncio.Lock()
        self.last_alarm_error: str | None = None
        self.last_site_error: str | None = None
        authority = f"{url_host(self.host)}:{self.port}"
        scheme = "https" if self.use_ssl else "http"
        self.base_url = f"{scheme}://{authority}"
        ws_scheme = "wss" if self.use_ssl else "ws"
        self.ws_url = f"{ws_scheme}://{authority}/api/ws/events/v1"

    @property
    def secrets(self) -> list[str]:
        """Values that must be scrubbed from logs/diagnostics."""
        return [self.host, self._username, self._password, self._token or ""]

    @property
    def ssl_option(self) -> Any:
        return self.verify_ssl if self.use_ssl else False

    async def async_token(self, force: bool = False) -> str:
        async with self._token_lock:
            if (
                not force
                and self._token
                and time.monotonic() < self._token_expiry - TOKEN_SAFETY_MARGIN
            ):
                return self._token
            data = {
                "grant_type": "password",
                "username": self._username,
                "password": self._password,
                "client_id": "GrantValidatorClient",
            }
            try:
                async with self._session.post(
                    f"{self.base_url}/idp/connect/token",
                    data=data,
                    ssl=self.ssl_option,
                    timeout=self._timeout,
                    allow_redirects=False,
                ) as resp:
                    if resp.status in (400, 401, 403):
                        raise XProtectAuthError(
                            f"token request rejected (HTTP {resp.status})"
                        )
                    if resp.status != 200:
                        raise XProtectGatewayError(
                            f"token endpoint returned HTTP {resp.status} - "
                            "is the API Gateway installed?"
                        )
                    payload = await _read_json_capped(resp)
            except XProtectError:
                raise
            except Exception as err:
                raise XProtectConnectionError(
                    f"cannot reach XProtect server: {type(err).__name__}"
                ) from err
            token = payload.get("access_token") if isinstance(payload, dict) else None
            if not token or not isinstance(token, str):
                raise XProtectGatewayError("token response had no access_token")
            expires_in = 3600
            if isinstance(payload, dict) and payload.get("expires_in"):
                try:
                    expires_in = int(payload["expires_in"])
                except (TypeError, ValueError):
                    expires_in = 3600
            expires_in = min(max(expires_in, 60), 86400)
            self._token = token
            self._token_expiry = time.monotonic() + expires_in
            _LOGGER.debug("XProtect token obtained, expires_in=%s", expires_in)
            return self._token

    async def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict | None = None,
        json_body: Any = None,
    ) -> tuple[int, Any]:
        """One request, one 401 retry with a fresh token. No redirects."""
        for attempt in (0, 1):
            token = await self.async_token(force=attempt == 1)
            try:
                async with self._session.request(
                    method,
                    f"{self.base_url}{path}",
                    headers={
                        "Authorization": f"Bearer {token}",
                        "Content-Type": "application/json; charset=utf-8",
                    },
                    params=params,
                    json=json_body,
                    ssl=self.ssl_option,
                    timeout=self._timeout,
                    allow_redirects=False,
                ) as resp:
                    if resp.status == 401 and attempt == 0:
                        continue
                    if resp.status == 401:
                        raise XProtectAuthError("API rejected the token (HTTP 401)")
                    try:
                        payload = await _read_json_capped(resp)
                    except XProtectGatewayError:
                        if resp.status == 200:
                            raise
                        payload = None
                    return resp.status, payload
            except XProtectError:
                raise
            except Exception as err:
                raise XProtectConnectionError(
                    f"request failed: {type(err).__name__}"
                ) from err
        raise XProtectAuthError("API rejected the token (HTTP 401)")

    async def async_cameras(self):
        status, payload = await self._request("GET", "/api/rest/v1/cameras")
        if status != 200:
            raise XProtectGatewayError(
                f"cameras endpoint returned HTTP {status} - "
                "API Gateway missing or user lacks permission"
            )
        items = collection_items(payload)
        if items is None:
            raise XProtectGatewayError("cameras endpoint returned a malformed list")
        ids = [normalize_id(i.get("id") or i.get("Id")) for i in items]
        if any(i is None for i in ids) or len(set(ids)) != len(ids):
            raise XProtectGatewayError(
                "cameras endpoint returned missing or duplicate camera IDs"
            )
        return parse_cameras(payload)

    async def async_site_id(self) -> str | None:
        status, payload = await self._request("GET", "/api/rest/v1/sites")
        if status == 200:
            self.last_site_error = None
            return parse_site_id(payload)
        # Site ID is best-effort identity; permission/server errors
        # degrade to host identity instead of blocking setup.
        self.last_site_error = f"sites endpoint returned HTTP {status}"
        return None

    async def async_event_types(self) -> dict[str, dict[str, str]]:
        status, payload = await self._request("GET", "/api/rest/v1/eventTypes")
        if status != 200:
            raise XProtectGatewayError(
                f"eventTypes endpoint returned HTTP {status} - "
                "motion/communication kinds cannot be identified"
            )
        if collection_items(payload) is None:
            raise XProtectGatewayError("eventTypes endpoint returned a malformed list")
        return parse_event_types(payload)

    async def async_alarm_counts(self) -> tuple[bool | None, dict[str, int]]:
        """(supported, counts); None = error, not 'unsupported'."""
        status, payload = await self._request("GET", "/api/rest/v1/alarms")
        kind = alarm_status_kind(status)
        if kind == "supported":
            if collection_items(payload) is None:
                self.last_alarm_error = "alarms endpoint returned a malformed list"
                return None, {}
            self.last_alarm_error = None
            return True, parse_alarm_counts(payload)
        if kind == "unsupported":
            self.last_alarm_error = None
            return False, {}
        self.last_alarm_error = f"alarms endpoint returned HTTP {status}"
        return None, {}

    async def async_ptz_presets(self, camera_id: str) -> list[dict[str, Any]]:
        status, payload = await self._request(
            "GET",
            f"/api/rest/v1/cameras/{quote(str(camera_id), safe='')}/ptzPresets",
        )
        if status != 200:
            raise XProtectGatewayError(
                f"PTZ presets returned HTTP {status} "
                "(needs XProtect 2024 R2+ and a PTZ camera)"
            )
        items = collection_items(payload)
        if items is None:
            raise XProtectGatewayError("PTZ presets returned a malformed list")
        return items

    async def async_goto_ptz_preset(self, camera_id: str, preset_id: str) -> None:
        status, _ = await self._request(
            "POST",
            f"/api/rest/v1/cameras/{quote(str(camera_id), safe='')}"
            f"/ptzPresets/{quote(str(preset_id), safe='')}",
            params={"task": "Goto"},
        )
        if status not in (200, 201, 202, 204):
            raise XProtectGatewayError(
                f"PTZ Goto task returned HTTP {status} "
                "(needs XProtect 2024 R2+)"
            )

    # -- generic device discovery -------------------------------------
    async def async_camera_stream_codecs(self, camera_id: str) -> list[str]:
        """Configured codecs; [] (Unknown) when settings unavailable."""
        try:
            status, payload = await self._request(
                "GET",
                f"/api/rest/v1/cameras/{quote(str(camera_id), safe='')}/settings",
            )
        except XProtectError:
            return []
        if status != 200:
            return []
        return parse_stream_codecs(payload)

    async def async_devices(self, resource_type: str):
        """(supported, devices) for one channel type; 404/405/501 = absent."""
        endpoint = DEVICE_ENDPOINTS.get(resource_type, resource_type)
        status, payload = await self._request(
            "GET", f"/api/rest/v1/{endpoint}"
        )
        if status in (404, 405, 501):
            return False, []
        if status != 200:
            raise XProtectGatewayError(
                f"{resource_type} endpoint returned HTTP {status}"
            )
        if collection_items(payload) is None:
            raise XProtectGatewayError(
                f"{resource_type} endpoint returned a malformed list"
            )
        return True, parse_devices(payload, resource_type)

    async def async_named_collection(self, resource: str):
        """(supported, [{id, name}]) for hardware/recordingServers/sites..."""
        status, payload = await self._request("GET", f"/api/rest/v1/{resource}")
        if status in (404, 405, 501):
            return False, []
        if status != 200:
            raise XProtectGatewayError(
                f"{resource} endpoint returned HTTP {status}"
            )
        if collection_items(payload) is None:
            raise XProtectGatewayError(
                f"{resource} endpoint returned a malformed list"
            )
        return True, parse_named_items(payload)

    async def async_output_task(self, output_id: str, task: str) -> None:
        """Activate / Deactivate / Trigger an output (2024 R2+)."""
        if task not in ("Activate", "Deactivate", "Trigger"):
            raise XProtectGatewayError(f"unknown output task {task!r}")
        status, _ = await self._request(
            "POST",
            f"/api/rest/v1/outputs/{quote(str(output_id), safe='')}",
            params={"task": task},
        )
        if status not in (200, 201, 202, 204):
            raise XProtectGatewayError(
                f"output {task} task returned HTTP {status} "
                "(needs XProtect 2024 R2+)"
            )

    # -- PTZ absolute position ------------------------------------------
    async def async_ptz_absolute_position(self, camera_id: str):
        status, payload = await self._request(
            "POST",
            f"/api/rest/v1/cameras/{quote(str(camera_id), safe='')}",
            params={"task": "GetPtzAbsolutePosition"},
        )
        if status not in (200, 201, 202):
            raise XProtectGatewayError(
                f"GetPtzAbsolutePosition returned HTTP {status} "
                "(needs XProtect 2024 R2+)"
            )
        position = parse_ptz_position(payload)
        if position is None:
            raise XProtectGatewayError(
                "GetPtzAbsolutePosition reply had no pan/tilt/zoom"
            )
        return position

    async def async_set_ptz_absolute_position(
        self,
        camera_id: str,
        pan: float,
        tilt: float,
        zoom: float,
        speed: float | None = None,
        allow_repeats: bool = True,
    ) -> None:
        status, _ = await self._request(
            "POST",
            f"/api/rest/v1/cameras/{quote(str(camera_id), safe='')}",
            params={"task": "SetPtzAbsolutePosition"},
            json_body={
                "pan": pan,
                "tilt": tilt,
                "zoom": zoom,
                **({"speed": speed} if speed is not None else {}),
                "allowRepeats": allow_repeats,
            },
        )
        if status not in (200, 201, 202, 204):
            raise XProtectGatewayError(
                f"SetPtzAbsolutePosition returned HTTP {status} "
                "(needs XProtect 2024 R2+)"
            )

    # -- user-defined events / stored events ----------------------------
    async def async_user_defined_events(self):
        status, payload = await self._request(
            "GET", "/api/rest/v1/userDefinedEvents"
        )
        if status in (404, 405, 501):
            return False, []
        if status != 200:
            raise XProtectGatewayError(
                f"userDefinedEvents endpoint returned HTTP {status}"
            )
        if collection_items(payload) is None:
            raise XProtectGatewayError(
                "userDefinedEvents endpoint returned a malformed list"
            )
        return True, parse_user_defined_events(payload)

    async def async_trigger_event(self, event_type_id: str) -> None:
        """Trigger a user-defined event (Events REST API)."""
        status, _ = await self._request(
            "POST",
            "/api/rest/v1/events",
            json_body={"type": str(event_type_id)},
        )
        if status not in (200, 201, 202, 204):
            raise XProtectGatewayError(
                f"trigger event returned HTTP {status} - check the "
                "role may trigger this user-defined event"
            )

    async def async_stored_events(
        self, *, page: int = 0, size: int = 10
    ) -> list[dict[str, Any]]:
        status, payload = await self._request(
            "GET",
            "/api/rest/v1/events",
            params={
                "page": page,
                "size": size,
                "include": "data",
                "orderBy": "desc:'time'",
            },
        )
        if status != 200:
            raise XProtectGatewayError(
                f"stored events returned HTTP {status}"
            )
        items = collection_items(payload)
        if items is None:
            raise XProtectGatewayError("stored events returned a malformed list")
        return items

    # -- alarms ----------------------------------------------------------
    async def async_alarms(self):
        """(supported, [alarm detail dicts])."""
        status, payload = await self._request(
            "GET", "/api/rest/v1/alarms", params={"page": 0, "size": 100}
        )
        kind = alarm_status_kind(status)
        if kind == "unsupported":
            self.last_alarm_error = None
            return False, []
        if kind != "supported":
            self.last_alarm_error = f"alarms endpoint returned HTTP {status}"
            return None, []
        if collection_items(payload) is None:
            self.last_alarm_error = "alarms endpoint returned a malformed list"
            return None, []
        self.last_alarm_error = None
        return True, parse_alarms(payload)

    async def async_alarm_states(self):
        return await self.async_named_collection("alarmStates")

    async def async_alarm_priorities(self):
        return await self.async_named_collection("alarmPriorities")

    async def async_update_alarm(
        self,
        alarm_id: str,
        *,
        state_id: str | None = None,
        priority_id: str | None = None,
        comment: str | None = None,
        reason_for_closing: str | None = None,
    ) -> None:
        # The gateway requires all five fields; null means unchanged for
        # assignedTo, and callers fill state/priority from the current alarm
        # when only one of them is changing.
        body: dict[str, Any] = {
            "state": state_id,
            "priority": priority_id,
            "comment": comment,
            "assignedTo.displayName": None,
            "reasonForClosing": reason_for_closing,
        }
        if not body:
            raise XProtectGatewayError("nothing to update on the alarm")
        status, _ = await self._request(
            "PATCH",
            f"/api/rest/v1/alarms/{quote(str(alarm_id), safe='')}",
            json_body=body,
        )
        if status not in (200, 201, 202, 204):
            raise XProtectGatewayError(
                f"update alarm returned HTTP {status} "
                "(alarms need Express+ with Alarm Manager)"
            )

    async def async_trigger_alarm(
        self, *, name: str, message: str, source_id: str
    ) -> dict[str, Any] | None:
        status, payload = await self._request(
            "POST",
            "/api/rest/v1/alarms",
            json_body={"name": name, "message": message, "source": source_id},
        )
        if status not in (200, 201, 202):
            raise XProtectGatewayError(
                f"trigger alarm returned HTTP {status} "
                "(alarms need Express+ with Alarm Manager)"
            )
        if isinstance(payload, dict) and isinstance(payload.get("data"), dict):
            return payload["data"]
        return None

    # -- bookmarks / evidence locks --------------------------------------
    async def async_create_bookmark(
        self,
        *,
        camera_id: str,
        header: str,
        description: str | None,
        time_begin: str,
        time_triggered: str,
        time_end: str,
        reference: str | None = None,
    ) -> None:
        body: dict[str, Any] = {
            "header": header,
            "timeBegin": time_begin,
            "timeTriggered": time_triggered,
            "timeEnd": time_end,
            "devicePath": {"type": "cameras", "id": str(camera_id)},
        }
        if description:
            body["description"] = description
        if reference:
            body["reference"] = reference
        status, _ = await self._request(
            "POST", "/api/rest/v1/bookmarks", json_body=body
        )
        if status not in (200, 201, 202, 204):
            raise XProtectGatewayError(
                f"create bookmark returned HTTP {status} "
                "(bookmarks need XProtect Professional+ or above, "
                "2024 R2+)"
            )

    async def async_create_evidence_lock(
        self,
        *,
        camera_id: str,
        header: str,
        description: str | None,
        start_time: str,
        tag_time: str,
        end_time: str,
        retention_expire: str | None = None,
        reference: str | None = None,
    ) -> None:
        body: dict[str, Any] = {
            "header": header,
            "startTime": start_time,
            "tagTime": tag_time,
            "endTime": end_time,
            "devicePaths": [{"type": "cameras", "id": str(camera_id)}],
        }
        if description:
            body["description"] = description
        if reference:
            body["reference"] = reference
        if retention_expire:
            body["retentionExpire"] = retention_expire
        status, _ = await self._request(
            "POST", "/api/rest/v1/evidenceLocks", json_body=body
        )
        if status not in (200, 201, 202, 204):
            raise XProtectGatewayError(
                f"create evidence lock returned HTTP {status} "
                "(evidence locks need XProtect Corporate, 2024 R2+)"
            )

    async def async_camera_snapshot_at(
        self, camera_id: str, timestamp: str
    ) -> bytes | None:
        """Recorded still at a past time (JpegGet task, 2025 R3+).

        Staff-documented: POST cameras/{id}?task=JpegGet with
        {"timeStamp": ISO8601}. Recorded resolution only. Returns
        None on older gateways instead of failing the tile.
        """
        return await self._async_jpeg_task(
            camera_id, "JpegGet", {"timeStamp": timestamp}
        )

    async def async_camera_snapshot(
        self, camera_id: str, width: int | None = None, height: int | None = None
    ) -> bytes | None:
        """Live JPEG via the JpegGetLive camera task (XProtect 2025 R1+)."""
        body: dict[str, Any] = {}
        if width:
            body["width"] = width
        if height:
            body["height"] = height
        return await self._async_jpeg_task(camera_id, "JpegGetLive", body)

    async def _async_jpeg_task(
        self, camera_id: str, task: str, body: dict[str, Any]
    ) -> bytes | None:
        """Run a JPEG camera task; None on older gateways/failure.

        The exact response envelope is not fully documented, so raw
        JPEG bytes and base64 JSON forms are both accepted; nothing
        is faked when neither appears.
        """
        import base64

        try:
            token = await self.async_token()
            async with self._session.post(
                f"{self.base_url}/api/rest/v1/cameras/{camera_id}",
                params={"task": task},
                json=body or None,
                headers={
                    "Authorization": f"Bearer {token}",
                    "Content-Type": "application/json",
                },
                ssl=self.ssl_option,
                timeout=self._timeout,
                allow_redirects=False,
            ) as resp:
                if resp.status >= 400:
                    return None
                raw = await resp.read()
        except Exception:  # snapshot is best-effort; tile keeps WebRTC
            return None
        if raw[:2] == b"\xff\xd8":  # JPEG magic
            return raw
        try:
            payload = json.loads(raw)
        except (ValueError, UnicodeDecodeError):
            return None
        data = payload.get("data", payload) if isinstance(payload, dict) else {}
        if isinstance(data, dict):
            for key in ("image", "content", "jpeg", "bytes", "data"):
                value = data.get(key)
                if isinstance(value, str) and value:
                    try:
                        decoded = base64.b64decode(value)
                    except ValueError:
                        continue
                    if decoded[:2] == b"\xff\xd8":
                        return decoded
        return None

    # -- WebRTC signaling (gateway is the offerer) -----------------------
    async def async_webrtc_create_session(
        self,
        device_id: str,
        *,
        include_audio: bool = True,
        playback_time: str | None = None,
        skip_gaps: bool = True,
        speed: float | None = None,
    ) -> tuple[str, str]:
        """Returns (session_id, offer_sdp)."""
        session_id, offer, _ice = await self.async_webrtc_create_session_full(
            device_id,
            include_audio=include_audio,
            playback_time=playback_time,
            skip_gaps=skip_gaps,
            speed=speed,
        )
        return session_id, offer

    async def async_webrtc_create_session_full(
        self,
        device_id: str,
        *,
        include_audio: bool = True,
        playback_time: str | None = None,
        skip_gaps: bool = True,
        speed: float | None = None,
    ) -> tuple[str, str, list[dict[str, Any]]]:
        """Returns (session_id, offer_sdp, ice_servers)."""
        body: dict[str, Any] = {
            "deviceId": str(device_id),
            "includeAudio": include_audio,
        }
        if playback_time:
            node: dict[str, Any] = {
                "playbackTime": playback_time,
                "skipGaps": skip_gaps,
            }
            if speed:
                node["speed"] = speed
            body["playbackTimeNode"] = node
        status, payload = await self._request(
            "POST", "/api/rest/v1/webRTC/session", json_body=body
        )
        if status not in (200, 201) or not isinstance(payload, dict):
            raise XProtectGatewayError(
                f"WebRTC session create returned HTTP {status} "
                "(needs an H.264 camera; audio needs 2025 R2+)"
            )
        data = payload.get("data") if isinstance(payload.get("data"), dict) else payload
        session_id = data.get("sessionId")
        offer = data.get("offerSDP")
        if not session_id or not offer:
            raise XProtectGatewayError(
                "WebRTC session reply had no sessionId/offerSDP"
            )
        ice = data.get("iceServers")
        return (
            str(session_id),
            str(offer),
            [s for s in ice if isinstance(s, dict)] if isinstance(ice, list) else [],
        )

    async def async_webrtc_send_answer(
        self, session_id: str, answer_sdp: str
    ) -> None:
        status, _ = await self._request(
            "PATCH",
            f"/api/rest/v1/webRTC/session/{quote(str(session_id), safe='')}",
            json_body={"answerSDP": answer_sdp},
        )
        if status not in (200, 201, 202, 204):
            raise XProtectGatewayError(
                f"WebRTC answer returned HTTP {status}"
            )

    async def async_webrtc_send_candidates(
        self, session_id: str, candidates: list[str]
    ) -> None:
        if not candidates:
            return
        status, _ = await self._request(
            "POST",
            f"/api/rest/v1/webRTC/iceCandidates/{quote(str(session_id), safe='')}",
            json_body={"candidates": candidates},
        )
        if status not in (200, 201, 202, 204):
            raise XProtectGatewayError(
                f"WebRTC ICE candidates returned HTTP {status}"
            )

    async def async_webrtc_get_candidates(
        self, session_id: str
    ) -> list[str]:
        status, payload = await self._request(
            "GET",
            f"/api/rest/v1/webRTC/iceCandidates/{quote(str(session_id), safe='')}",
        )
        if status != 200 or not isinstance(payload, dict):
            raise XProtectGatewayError(
                f"WebRTC ICE candidate poll returned HTTP {status}"
            )
        data = payload.get("data") if isinstance(payload.get("data"), dict) else payload
        candidates = data.get("candidates") if isinstance(data, dict) else None
        if not isinstance(candidates, list):
            return []
        return [str(c) for c in candidates if c]

    async def async_validate_websocket(
        self, event_types: dict[str, dict[str, str]] | None = None
    ) -> None:
        """Prove the Event/State websocket handshake, then close."""
        token = await self.async_token()
        try:
            async with self._session.ws_connect(
                self.ws_url,
                headers={"Authorization": f"Bearer {token}"},
                ssl=self.ssl_option,
                heartbeat=30,
            ) as ws:
                await async_websocket_handshake(ws, event_types=event_types)
        except XProtectError:
            raise
        except Exception as err:
            raise XProtectConnectionError(
                f"websocket validation failed: {type(err).__name__}"
            ) from err

    async def async_validate(self, *, check_websocket: bool = True) -> dict[str, Any]:
        """Config-flow validation: cameras + event types + websocket."""
        cameras = await self.async_cameras()
        if not cameras:
            raise XProtectGatewayError(
                "no cameras are visible to this user - check the role's "
                "camera permissions in XProtect"
            )
        if not any(cam.enabled for cam in cameras):
            raise XProtectGatewayError(
                "all visible cameras are disabled in XProtect"
            )
        site_id = await self.async_site_id()
        event_types = await self.async_event_types()
        kinds = {v["kind"] for v in event_types.values()}
        if not event_types or "motion_started" not in kinds:
            raise XProtectGatewayError(
                "eventTypes did not include a Motion Started type - "
                "motion sensors would never move"
            )
        alarms_ok, _ = await self.async_alarm_counts()
        websocket_ok = False
        if check_websocket:
            await self.async_validate_websocket(event_types)
            websocket_ok = True
        degraded = []
        if alarms_ok is None:
            degraded.append("alarms_error")
        if self.last_site_error:
            degraded.append("site_id_unavailable")
        return {
            "camera_count": len(cameras),
            "enabled_camera_count": sum(1 for c in cameras if c.enabled),
            "site_id": site_id,
            "system_id": system_identity(site_id, self.host),
            "host": self.host,
            "alarms_supported": alarms_ok,
            "alarms_error": self.last_alarm_error,
            "site_error": self.last_site_error,
            "event_type_count": len(event_types),
            "websocket_connected": websocket_ok,
            "degraded": degraded,
        }
