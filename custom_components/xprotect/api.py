"""API Gateway client for XProtect Connect.

Auth: OAuth2 password grant against the XProtect identity provider
(POST /idp/connect/token, client_id=GrantValidatorClient, basic user),
then Bearer token on /api/rest/v1/... calls. Tokens live ~3600 s;
we cache, refresh before expiry, and retry once on a 401 with a fresh
token. Credentials are never logged; host appears only at debug level
in the coordinator, never here.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

try:
    import aiohttp
except ImportError:  # pragma: no cover - offline tests stub the session
    aiohttp = None  # type: ignore[assignment]

try:
    from .const import REQUEST_TIMEOUT, TOKEN_SAFETY_MARGIN
    from .protocol import parse_alarm_counts, parse_cameras, parse_event_types, parse_site_id
except ImportError:  # pragma: no cover - standalone tests
    from const import REQUEST_TIMEOUT, TOKEN_SAFETY_MARGIN  # type: ignore
    from protocol import parse_alarm_counts, parse_cameras, parse_event_types, parse_site_id  # type: ignore

_LOGGER = logging.getLogger(__name__)


class XProtectError(Exception):
    """Base error."""


class XProtectConnectionError(XProtectError):
    """Server unreachable / timed out."""


class XProtectAuthError(XProtectError):
    """Credentials rejected."""


class XProtectGatewayError(XProtectError):
    """Connected, but the API Gateway API is not answering as expected."""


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
        self._session = session
        self.host = host
        self.port = port
        self._username = username
        self._password = password
        self.use_ssl = use_ssl
        self.verify_ssl = verify_ssl
        self._timeout = timeout
        self._token: str | None = None
        self._token_expiry: float = 0.0
        self._token_lock = asyncio.Lock()
        scheme = "https" if use_ssl else "http"
        self.base_url = f"{scheme}://{host}:{port}"
        ws_scheme = "wss" if use_ssl else "ws"
        self.ws_url = f"{ws_scheme}://{host}:{port}/api/ws/events/v1"

    # -- token ---------------------------------------------------------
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
                    ssl=self.verify_ssl if self.use_ssl else False,
                    timeout=self._timeout,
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
                    payload = await resp.json(content_type=None)
            except XProtectError:
                raise
            except Exception as err:  # aiohttp/timeout/ssl, type varies
                raise XProtectConnectionError(
                    f"cannot reach XProtect server: {type(err).__name__}"
                ) from err
            token = payload.get("access_token") if isinstance(payload, dict) else None
            if not token:
                raise XProtectGatewayError("token response had no access_token")
            expires_in = 3600
            if isinstance(payload, dict) and payload.get("expires_in"):
                try:
                    expires_in = int(payload["expires_in"])
                except (TypeError, ValueError):
                    expires_in = 3600
            self._token = str(token)
            self._token_expiry = time.monotonic() + expires_in
            _LOGGER.debug("XProtect token obtained, expires_in=%s", expires_in)
            return self._token

    # -- REST ----------------------------------------------------------
    async def _request(
        self, method: str, path: str, *, params: dict | None = None
    ) -> tuple[int, Any]:
        """One request, one 401 retry with a fresh token."""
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
                    ssl=self.verify_ssl if self.use_ssl else False,
                    timeout=self._timeout,
                ) as resp:
                    if resp.status == 401 and attempt == 0:
                        continue
                    if resp.status == 401:
                        raise XProtectAuthError("API rejected the token (HTTP 401)")
                    payload: Any = None
                    try:
                        payload = await resp.json(content_type=None)
                    except Exception:
                        payload = None
                    return resp.status, payload
            except XProtectError:
                raise
            except Exception as err:
                raise XProtectConnectionError(
                    f"request failed: {type(err).__name__}"
                ) from err
        raise XProtectAuthError("API rejected the token (HTTP 401)")  # unreachable

    async def async_cameras(self):
        status, payload = await self._request("GET", "/api/rest/v1/cameras")
        if status != 200:
            raise XProtectGatewayError(
                f"cameras endpoint returned HTTP {status} - "
                "API Gateway missing or user lacks permission"
            )
        return parse_cameras(payload)

    async def async_site_id(self) -> str | None:
        try:
            status, payload = await self._request("GET", "/api/rest/v1/sites")
        except XProtectError:
            return None
        return parse_site_id(payload) if status == 200 else None

    async def async_event_types(self) -> dict[str, dict[str, str]]:
        status, payload = await self._request("GET", "/api/rest/v1/eventTypes")
        if status != 200:
            _LOGGER.debug("eventTypes returned HTTP %s; kinds by name only", status)
            return {}
        return parse_event_types(payload)

    async def async_alarm_counts(self) -> tuple[bool, dict[str, int]]:
        """(supported, counts). Essential+ has no Alarm Manager."""
        status, payload = await self._request("GET", "/api/rest/v1/alarms")
        if status != 200:
            return False, {}
        return True, parse_alarm_counts(payload)

    async def async_ptz_presets(self, camera_id: str) -> list[dict[str, Any]]:
        status, payload = await self._request(
            "GET", f"/api/rest/v1/cameras/{camera_id}/ptzPresets"
        )
        if status != 200:
            raise XProtectGatewayError(
                f"PTZ presets returned HTTP {status} "
                "(needs XProtect 2024 R2+ and a PTZ camera)"
            )
        if isinstance(payload, dict) and isinstance(payload.get("data"), list):
            return payload["data"]
        return payload if isinstance(payload, list) else []

    async def async_goto_ptz_preset(self, camera_id: str, preset_id: str) -> None:
        status, _ = await self._request(
            "POST",
            f"/api/rest/v1/cameras/{camera_id}/ptzPresets/{preset_id}",
            params={"task": "Goto"},
        )
        if status not in (200, 201, 202, 204):
            raise XProtectGatewayError(
                f"PTZ Goto task returned HTTP {status} "
                "(needs XProtect 2024 R2+)"
            )

    async def async_validate(self) -> dict[str, Any]:
        """Config-flow validation: token + cameras + feature detection."""
        cameras = await self.async_cameras()
        site_id = await self.async_site_id()
        alarms_ok, _ = await self.async_alarm_counts()
        return {
            "camera_count": len(cameras),
            "site_id": site_id,
            "alarms_supported": alarms_ok,
        }
