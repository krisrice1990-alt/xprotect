"""Pure parsing / state logic for XProtect Connect.

No Home Assistant imports, no network: everything here is unit-testable
offline against fixtures shaped like the documented Milestone payloads.

Documented shapes relied on (Milestone API Gateway docs + samples):
- Config REST collections: {"data": [ {...}, ... ]} or a bare list.
  Camera items carry id / name / displayName / enabled and a "links"
  or parent reference; field spelling varies by version, so parsing is
  deliberately tolerant.
- Event and State WebSocket: commands authenticate / startSession /
  addSubscription / getState; events arrive as CloudEvents objects,
  either singly or under an "events" list:
  {"specversion": "1.0", "type": "<event-type-guid>",
   "source": "cameras/<camera-guid>", "id": "...", "time": "...",
   "data": {...}}
- Event types are discovered from GET /api/rest/v1/eventTypes and
  classified by name ("Motion Started", "Communication Error", ...),
  never by hardcoded GUID.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

# Event kinds we turn into entity state.
KIND_MOTION_STARTED = "motion_started"
KIND_MOTION_STOPPED = "motion_stopped"
KIND_COMM_STARTED = "communication_started"
KIND_COMM_ERROR = "communication_error"
KIND_COMM_STOPPED = "communication_stopped"
KIND_ALARM = "alarm"
KIND_OTHER = "other"


def scrub(text: str | None, secrets: list[str | None]) -> str | None:
    """Remove secret/host substrings from text destined for logs/files."""
    if text is None:
        return None
    out = text
    for secret in secrets:
        if secret:
            out = out.replace(secret, "**REDACTED**")
    return out


def _as_list(payload: Any) -> list[dict[str, Any]]:
    if isinstance(payload, list):
        return [x for x in payload if isinstance(x, dict)]
    if isinstance(payload, dict):
        for key in ("data", "items", "cameras", "alarms", "eventTypes", "sites"):
            value = payload.get(key)
            if isinstance(value, list):
                return [x for x in value if isinstance(x, dict)]
    return []


def _truthy(value: Any, default: bool = True) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in ("true", "1", "yes", "enabled")
    return bool(value)


@dataclass(frozen=True)
class Camera:
    id: str
    name: str
    enabled: bool = True
    model: str | None = None
    hardware_id: str | None = None


def parse_cameras(payload: Any) -> list[Camera]:
    cameras: list[Camera] = []
    for item in _as_list(payload):
        cam_id = item.get("id") or item.get("Id")
        if not cam_id:
            continue
        name = (
            item.get("displayName")
            or item.get("name")
            or item.get("Name")
            or str(cam_id)
        )
        parent = item.get("parent") or {}
        hardware_id = None
        if isinstance(parent, dict):
            hardware_id = parent.get("id")
        hardware_id = hardware_id or item.get("hardwareId") or item.get("parentId")
        cameras.append(
            Camera(
                id=str(cam_id),
                name=str(name),
                enabled=_truthy(item.get("enabled"), True),
                model=item.get("model") or item.get("deviceModel"),
                hardware_id=str(hardware_id) if hardware_id else None,
            )
        )
    return cameras


def parse_site_id(payload: Any) -> str | None:
    """Best-effort stable server identity from GET /sites."""
    for item in _as_list(payload):
        site_id = item.get("id") or item.get("Id")
        if site_id:
            return str(site_id)
    if isinstance(payload, dict):
        site_id = payload.get("id")
        if site_id:
            return str(site_id)
    return None


def classify_event_type_name(name: str) -> str:
    """Map an XProtect event-type display name to an entity kind."""
    n = re.sub(r"[^a-z]+", " ", name.lower()).strip()
    if "motion" in n and ("started" in n or "detected" in n or n.endswith("motion")):
        # "Motion Stopped" handled first below via stopped check order.
        if "stopped" in n or "ended" in n:
            return KIND_MOTION_STOPPED
        return KIND_MOTION_STARTED
    if "motion" in n and ("stopped" in n or "ended" in n):
        return KIND_MOTION_STOPPED
    if "communication" in n or "responding" in n:
        if "error" in n or "lost" in n or "not responding" in n:
            return KIND_COMM_ERROR
        if "stopped" in n:
            return KIND_COMM_STOPPED
        if "started" in n or "restored" in n or n.endswith("responding"):
            return KIND_COMM_STARTED
    if "alarm" in n:
        return KIND_ALARM
    return KIND_OTHER


def parse_event_types(payload: Any) -> dict[str, dict[str, str]]:
    """Return {event_type_id: {"name": ..., "kind": ...}}."""
    result: dict[str, dict[str, str]] = {}
    for item in _as_list(payload):
        type_id = item.get("id") or item.get("Id")
        if not type_id:
            continue
        name = str(
            item.get("displayName") or item.get("name") or item.get("Name") or ""
        )
        result[str(type_id)] = {
            "name": name,
            "kind": classify_event_type_name(name),
        }
    return result


@dataclass(frozen=True)
class XProtectEvent:
    id: str | None
    type_id: str | None
    kind: str
    type_name: str | None
    source: str | None  # e.g. "cameras/<guid>"
    source_id: str | None  # guid part only
    resource_type: str | None  # e.g. "cameras"
    time: str | None
    data: dict[str, Any] = field(default_factory=dict)

    def as_bus_payload(self, entry_id: str) -> dict[str, Any]:
        """Payload for the HA event bus. No credentials, ever."""
        return {
            "config_entry_id": entry_id,
            "event_id": self.id,
            "event_type_id": self.type_id,
            "event_type_name": self.type_name,
            "kind": self.kind,
            "source": self.source,
            "source_id": self.source_id,
            "resource_type": self.resource_type,
            "time": self.time,
            "data": self.data,
        }


def parse_cloud_event(
    raw: Any, event_types: dict[str, dict[str, str]] | None = None
) -> XProtectEvent | None:
    if not isinstance(raw, dict):
        return None
    type_id = raw.get("type")
    source = raw.get("source")
    if type_id is None and source is None and "id" not in raw:
        return None
    resource_type = source_id = None
    if isinstance(source, str) and "/" in source:
        resource_type, _, source_id = source.partition("/")
        source_id = source_id or None
    elif isinstance(source, str):
        source_id = source
    info = (event_types or {}).get(str(type_id), {}) if type_id else {}
    # Some payloads embed a readable name; prefer discovery, fall back.
    name = info.get("name") or raw.get("eventTypeName") or raw.get("name")
    kind = info.get("kind")
    if not kind or kind == KIND_OTHER:
        kind = classify_event_type_name(str(name)) if name else KIND_OTHER
    data = raw.get("data")
    return XProtectEvent(
        id=str(raw["id"]) if raw.get("id") else None,
        type_id=str(type_id) if type_id else None,
        kind=kind,
        type_name=str(name) if name else None,
        source=str(source) if source else None,
        source_id=source_id,
        resource_type=resource_type,
        time=str(raw["time"]) if raw.get("time") else None,
        data=data if isinstance(data, dict) else {},
    )


def extract_events(
    message: Any, event_types: dict[str, dict[str, str]] | None = None
) -> list[XProtectEvent]:
    """Pull CloudEvents out of a websocket message of unknown wrapping."""
    events: list[XProtectEvent] = []
    if isinstance(message, dict):
        raw_list = message.get("events")
        if isinstance(raw_list, list):
            for raw in raw_list:
                event = parse_cloud_event(raw, event_types)
                if event:
                    events.append(event)
            return events
        # getState replies may nest state entries similarly.
        for key in ("state", "states", "data"):
            value = message.get(key)
            if isinstance(value, list):
                for raw in value:
                    event = parse_cloud_event(raw, event_types)
                    if event:
                        events.append(event)
                if events:
                    return events
        event = parse_cloud_event(message, event_types)
        if event and (event.type_id or event.source):
            events.append(event)
    elif isinstance(message, list):
        for raw in message:
            event = parse_cloud_event(raw, event_types)
            if event:
                events.append(event)
    return events


@dataclass
class CameraState:
    motion: bool | None = None  # None = unknown yet
    motion_until: float | None = None  # monotonic deadline for auto-off
    online: bool | None = None
    alarm: bool | None = None
    last_event_time: str | None = None
    last_event_kind: str | None = None


class StateTracker:
    """Entity state derived from events. Unknown stays unknown."""

    def __init__(self, motion_off_delay: float = 30.0) -> None:
        self.motion_off_delay = motion_off_delay
        self.cameras: dict[str, CameraState] = {}
        self.last_event: XProtectEvent | None = None

    def _state(self, camera_id: str) -> CameraState:
        return self.cameras.setdefault(camera_id, CameraState())

    def apply(self, event: XProtectEvent, now: float) -> bool:
        """Apply one event. Returns True if entity state changed."""
        self.last_event = event
        if not event.source_id:
            return False
        state = self._state(event.source_id)
        state.last_event_time = event.time
        state.last_event_kind = event.kind
        before = (state.motion, state.online, state.alarm)
        if event.kind == KIND_MOTION_STARTED:
            state.motion = True
            state.motion_until = now + self.motion_off_delay
            state.online = True
        elif event.kind == KIND_MOTION_STOPPED:
            state.motion = False
            state.motion_until = None
            state.online = True
        elif event.kind == KIND_COMM_STARTED:
            state.online = True
        elif event.kind in (KIND_COMM_ERROR, KIND_COMM_STOPPED):
            state.online = False
            state.motion = False
            state.motion_until = None
        elif event.kind == KIND_ALARM:
            state.alarm = True
        return before != (state.motion, state.online, state.alarm)

    def expire_motion(self, now: float) -> list[str]:
        """Auto-off motion where no Motion Stopped arrived in time."""
        changed = []
        for camera_id, state in self.cameras.items():
            if (
                state.motion
                and state.motion_until is not None
                and now >= state.motion_until
            ):
                state.motion = False
                state.motion_until = None
                changed.append(camera_id)
        return changed

    def set_alarm_counts(self, counts: dict[str, int]) -> None:
        """Set per-camera alarm state from a polled active-alarm list."""
        for camera_id, state in self.cameras.items():
            state.alarm = counts.get(camera_id, 0) > 0
        for camera_id, count in counts.items():
            self._state(camera_id).alarm = count > 0


def parse_alarm_counts(payload: Any) -> dict[str, int]:
    """Count active alarms per source camera id from an alarms payload.

    Alarm item shape varies; look for source references in the usual
    places and ignore alarms whose state reads closed/acknowledged-off.
    """
    counts: dict[str, int] = {}
    for item in _as_list(payload):
        state = str(item.get("state") or item.get("status") or "").lower()
        if state in ("closed", "inactive", "resolved"):
            continue
        source_id = None
        for key in ("sourceId", "cameraId", "deviceId"):
            if item.get(key):
                source_id = str(item[key])
                break
        if source_id is None:
            source = item.get("source")
            if isinstance(source, dict):
                source_id = source.get("id") or source.get("sourceId")
            elif isinstance(source, str) and "/" in source:
                source_id = source.partition("/")[2]
        if source_id:
            counts[str(source_id)] = counts.get(str(source_id), 0) + 1
    return counts


def alarms_supported(status: int | None) -> bool:
    """Feature detection: Essential+ / old versions reject alarms API."""
    return status == 200


def backoff_delay(attempt: int, minimum: float = 1.0, maximum: float = 300.0) -> float:
    """Exponential reconnect backoff, capped."""
    if attempt <= 0:
        return minimum
    return min(maximum, minimum * (2 ** min(attempt - 1, 20)))


def subscription_filters(
    event_types: dict[str, dict[str, str]] | None = None,
) -> list[dict[str, Any]]:
    """One include filter: all events from cameras.

    Subscribing to every camera event (not just motion) is what feeds
    the HA event bus; entity state is filtered locally by kind.
    """
    return [
        {
            "modifier": "include",
            "resourceTypes": ["cameras"],
            "sourceIds": ["*"],
            "eventTypes": ["*"],
        }
    ]
