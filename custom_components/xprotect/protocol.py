"""Pure parsing / state logic for XProtect.

No Home Assistant imports, no network: everything here is unit-testable
offline against fixtures shaped like the documented Milestone payloads.

Documented shapes relied on (Milestone API Gateway docs + samples):
- Config REST collections: {"data": [ {...}, ... ]} or a bare list.
  Camera items carry id / name / displayName / enabled and a "links"
  or parent reference; field spelling varies by version, so parsing is
  deliberately tolerant.
- Event and State WebSocket: commands startSession /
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

import ipaddress
import re
from collections import OrderedDict
from dataclasses import dataclass, field
from urllib.parse import quote, unquote
from typing import Any

# Event kinds we turn into entity state.
KIND_MOTION_STARTED = "motion_started"
KIND_MOTION_STOPPED = "motion_stopped"
KIND_COMM_STARTED = "communication_started"
KIND_COMM_ERROR = "communication_error"
KIND_COMM_STOPPED = "communication_stopped"
KIND_ALARM = "alarm"
KIND_INPUT_ACTIVATED = "input_activated"
KIND_INPUT_DEACTIVATED = "input_deactivated"
KIND_OUTPUT_ACTIVATED = "output_activated"
KIND_OUTPUT_DEACTIVATED = "output_deactivated"
KIND_RECORDING_STARTED = "recording_started"
KIND_RECORDING_STOPPED = "recording_stopped"
KIND_OTHER = "other"


def scrub(text: str | None, secrets: list[str | None]) -> str | None:
    """Remove secret/host substrings and common encoded variants."""
    if text is None:
        return None
    out = text
    variants: set[str] = set()
    for secret in secrets:
        if not secret:
            continue
        variants.update({secret, quote(secret, safe=""), unquote(secret)})
        if ":" in secret and not secret.startswith("["):
            variants.add(f"[{secret}]")
    for variant in sorted(variants, key=len, reverse=True):
        out = re.sub(re.escape(variant), "**REDACTED**", out, flags=re.IGNORECASE)
    return out


def normalize_id(value: Any) -> str | None:
    """Normalize GUID-like IDs for matching without changing display names."""
    if value is None:
        return None
    text = str(value).strip().strip("{}").lower()
    return text or None


def canonical_host(value: Any) -> str:
    """Validate and canonicalize a bare hostname/IP; reject URL-ish input."""
    if not isinstance(value, str):
        raise ValueError("host must be text")
    host = value.strip()
    if not host or any(ord(ch) <= 32 or ord(ch) == 127 for ch in host):
        raise ValueError("host is empty or contains whitespace/control characters")
    if any(ch in host for ch in "/\\?#@"):
        raise ValueError("enter a bare host/IP, not a URL")
    if host.startswith("[") or host.endswith("]"):
        if not (host.startswith("[") and host.endswith("]")):
            raise ValueError("malformed bracketed IPv6 host")
        inner = host[1:-1]
        try:
            addr = ipaddress.IPv6Address(inner)
            if addr.ipv4_mapped:
                return addr.ipv4_mapped.compressed
            return addr.compressed.lower()
        except ValueError as err:
            raise ValueError("malformed bracketed IPv6 host") from err
    if "%" in host:
        raise ValueError("IPv6 zone identifiers are not supported")
    # Bare IPv6 is accepted; a single colon means host:port, which is not.
    if host.count(":") > 1:
        try:
            addr = ipaddress.IPv6Address(host)
            if addr.ipv4_mapped:
                return addr.ipv4_mapped.compressed
            return addr.compressed.lower()
        except ValueError as err:
            raise ValueError("malformed IPv6 host") from err
    if ":" in host:
        raise ValueError("enter the port in the Port field, not in Host")
    host = host.rstrip(".").lower()
    if not host:
        raise ValueError("host is empty")
    try:
        return ipaddress.IPv4Address(host).compressed
    except ValueError:
        pass
    # Reject ambiguous all-numeric forms (0177.0.0.1, 2130706433, 1.2.3).
    if re.fullmatch(r"[0-9.]+", host) or re.fullmatch(r"0x[0-9a-f]+", host):
        raise ValueError("malformed IPv4 address")
    try:
        ascii_host = host.encode("idna").decode("ascii")
    except UnicodeError as err:
        raise ValueError("malformed hostname") from err
    if len(ascii_host) > 253:
        raise ValueError("hostname is too long")
    labels = ascii_host.split(".")
    for label in labels:
        if not label or len(label) > 63 or label.startswith("-") or label.endswith("-"):
            raise ValueError("malformed hostname")
        if not re.fullmatch(r"[a-z0-9-]+", label):
            raise ValueError("malformed hostname")
    return ascii_host


def url_host(host: str) -> str:
    """Host form for a URL authority (bracket IPv6)."""
    return f"[{host}]" if ":" in host else host


def endpoint_identity(host: str) -> str:
    """Fallback system identity: same host, regardless of port/SSL."""
    return f"host:{canonical_host(host)}"


def system_identity(site_id: Any, host: str) -> str:
    site = normalize_id(site_id)
    return f"site:{site}" if site else endpoint_identity(host)


def _as_list(payload: Any) -> list[dict[str, Any]]:
    if isinstance(payload, list):
        return [x for x in payload if isinstance(x, dict)]
    if isinstance(payload, dict):
        for key in ("array", "data", "items", "cameras", "alarms", "eventTypes", "sites"):
            value = payload.get(key)
            if isinstance(value, list):
                return [x for x in value if isinstance(x, dict)]
    return []


def collection_items(payload: Any) -> list[dict[str, Any]] | None:
    """Strict collection shape; None means malformed, [] means truly empty."""
    if isinstance(payload, list):
        return [x for x in payload if isinstance(x, dict)] if all(isinstance(x, dict) for x in payload) else None
    if isinstance(payload, dict):
        for key in ("array", "data", "items", "cameras", "alarms", "eventTypes", "sites"):
            if key in payload:
                value = payload[key]
                if isinstance(value, list) and all(isinstance(x, dict) for x in value):
                    return value
                return None
    return None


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
    gis: dict[str, Any] = field(default_factory=dict)


def parse_cameras(payload: Any) -> list[Camera]:
    cameras: list[Camera] = []
    seen: set[str] = set()
    for item in _as_list(payload):
        cam_id = normalize_id(item.get("id") or item.get("Id"))
        if not cam_id or cam_id in seen:
            continue
        seen.add(cam_id)
        name = (
            item.get("displayName")
            or item.get("name")
            or item.get("Name")
            or str(cam_id)
        )
        parent = item.get("parent") or {}
        hardware_id = None
        if isinstance(parent, dict):
            hardware_id = normalize_id(parent.get("id"))
        hardware_id = hardware_id or normalize_id(item.get("hardwareId") or item.get("parentId"))
        cameras.append(
            Camera(
                id=str(cam_id),
                name=str(name),
                enabled=_truthy(item.get("enabled"), True),
                model=str(item.get("model") or item.get("deviceModel")) if (item.get("model") or item.get("deviceModel")) else None,
                hardware_id=hardware_id,
                gis=parse_gis_fields(item),
            )
        )
    return cameras


def parse_site_id(payload: Any) -> str | None:
    """Best-effort stable server identity from GET /sites."""
    for item in _as_list(payload):
        site_id = item.get("id") or item.get("Id")
        if site_id:
            return normalize_id(site_id)
    if isinstance(payload, dict):
        site_id = payload.get("id")
        if site_id:
            return normalize_id(site_id)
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
    if "input" in n:
        if "deactivated" in n or "inactive" in n or "stopped" in n:
            return KIND_INPUT_DEACTIVATED
        if "activated" in n or "active" in n or "started" in n:
            return KIND_INPUT_ACTIVATED
    if "output" in n:
        if "deactivated" in n or "inactive" in n or "stopped" in n:
            return KIND_OUTPUT_DEACTIVATED
        if "activated" in n or "active" in n or "started" in n:
            return KIND_OUTPUT_ACTIVATED
    if "recording" in n:
        if "stopped" in n or "ended" in n:
            return KIND_RECORDING_STOPPED
        if "started" in n:
            return KIND_RECORDING_STARTED
    if "alarm" in n:
        return KIND_ALARM
    return KIND_OTHER


def parse_event_types(payload: Any) -> dict[str, dict[str, str]]:
    """Return {event_type_id: {"name": ..., "kind": ...}}."""
    result: dict[str, dict[str, str]] = {}
    for item in _as_list(payload):
        type_id = normalize_id(item.get("id") or item.get("Id"))
        if not type_id or type_id in result:
            continue
        name = str(
            item.get("displayName") or item.get("name") or item.get("Name") or ""
        )
        result[type_id] = {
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
    info = (event_types or {}).get(normalize_id(type_id) or "", {}) if type_id else {}
    # Some payloads embed a readable name; prefer discovery, fall back.
    name = info.get("name") or raw.get("eventTypeName") or raw.get("name")
    kind = info.get("kind")
    if not kind or kind == KIND_OTHER:
        kind = classify_event_type_name(str(name)) if name else KIND_OTHER
    data = raw.get("data")
    return XProtectEvent(
        id=str(raw["id"]) if raw.get("id") else None,
        type_id=normalize_id(type_id),
        kind=kind,
        type_name=str(name) if name else None,
        source=str(source) if source else None,
        source_id=normalize_id(source_id),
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
class DeviceState:
    online: bool | None = None
    active: bool | None = None  # input/output activated state
    recording: bool | None = None
    last_event_time: str | None = None
    last_event_kind: str | None = None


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
        # (resource_type, device_id) -> state, for non-camera channels
        # and camera recording state.
        self.devices: dict[tuple[str, str], DeviceState] = {}
        self.last_event: XProtectEvent | None = None

    def _state(self, camera_id: str) -> CameraState:
        return self.cameras.setdefault(camera_id, CameraState())

    def apply(self, event: XProtectEvent, now: float) -> bool:
        """Apply one event. Returns True if entity state changed."""
        self.last_event = event
        if not event.source_id:
            return False
        device_changed = self._apply_device(event)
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
        return device_changed or before != (state.motion, state.online, state.alarm)

    def _apply_device(self, event: XProtectEvent) -> bool:
        """Communication / input / output / recording state per device."""
        if not event.source_id:
            return False
        resource = (event.resource_type or "").lower() or "cameras"
        if resource == "inputevents":
            resource = "inputs"
        state = self.devices.setdefault((resource, event.source_id), DeviceState())
        state.last_event_time = event.time
        state.last_event_kind = event.kind
        before = (state.online, state.active, state.recording)
        if event.kind in (KIND_COMM_STARTED, KIND_MOTION_STARTED, KIND_MOTION_STOPPED):
            state.online = True
        elif event.kind in (KIND_COMM_ERROR, KIND_COMM_STOPPED):
            state.online = False
            state.active = False
        elif event.kind in (KIND_INPUT_ACTIVATED, KIND_OUTPUT_ACTIVATED):
            state.active = True
            state.online = True
        elif event.kind in (KIND_INPUT_DEACTIVATED, KIND_OUTPUT_DEACTIVATED):
            state.active = False
            state.online = True
        elif event.kind == KIND_RECORDING_STARTED:
            state.recording = True
            state.online = True
        elif event.kind == KIND_RECORDING_STOPPED:
            state.recording = False
        return before != (state.online, state.active, state.recording)

    def device_state(self, resource_type: str, device_id: str) -> DeviceState | None:
        return self.devices.get((resource_type.lower(), normalize_id(device_id) or device_id))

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
            state.alarm = counts.get(normalize_id(camera_id) or camera_id, 0) > 0
        for camera_id, count in counts.items():
            self._state(normalize_id(camera_id) or camera_id).alarm = count > 0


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
                source_id = normalize_id(item[key])
                break
        if source_id is None:
            source = item.get("source")
            if isinstance(source, dict):
                source_id = normalize_id(source.get("id") or source.get("sourceId"))
            elif isinstance(source, str) and "/" in source:
                source_id = normalize_id(source.partition("/")[2])
        if source_id:
            counts[source_id] = counts.get(source_id, 0) + 1
    return counts


def alarms_supported(status: int | None) -> bool:
    """True only on success; use alarm_status_kind to distinguish errors."""
    return status == 200


def alarm_status_kind(status: int | None) -> str:
    """supported | unsupported | error. Permission/server errors are errors."""
    if status == 200:
        return "supported"
    if status in (404, 405, 501):
        return "unsupported"
    return "error"


def backoff_delay(attempt: int, minimum: float = 1.0, maximum: float = 300.0) -> float:
    """Exponential reconnect backoff, capped."""
    if attempt <= 0:
        return minimum
    return min(maximum, minimum * (2 ** min(attempt - 1, 20)))


def subscription_filters(
    event_types: dict[str, dict[str, str]] | None = None,
) -> list[dict[str, Any]]:
    """One include filter: all events from all device channel types.

    Subscribing to every device event (not just motion) is what feeds
    the HA event bus; entity state is filtered locally by kind.
    """
    return [
        {
            "modifier": "include",
            "resourceTypes": [
                "cameras",
                "microphones",
                "speakers",
                "metadata",
                "inputs",
                "outputs",
            ],
            "sourceIds": ["*"],
            "eventTypes": ["*"],
        }
    ]


class EventDeduper:
    """Bounded replay dedupe; resume ID never regresses."""

    def __init__(self, max_seen: int = 1000) -> None:
        self.max_seen = max_seen
        self._seen: OrderedDict[str, None] = OrderedDict()
        self.last_event_id = ""
        self._last_time = ""

    def accept(self, event: XProtectEvent) -> bool:
        if event.id:
            if event.id in self._seen:
                return False
            self._seen[event.id] = None
            while len(self._seen) > self.max_seen:
                self._seen.popitem(last=False)
            self._advance(event)
        return True

    def _advance(self, event: XProtectEvent) -> None:
        assert event.id
        if not self.last_event_id:
            self.last_event_id = event.id
            self._last_time = event.time or ""
            return
        if self.last_event_id.isdigit() and event.id.isdigit():
            if int(event.id) > int(self.last_event_id):
                self.last_event_id = event.id
                self._last_time = event.time or self._last_time
            return
        # Non-numeric IDs: only advance on non-regressing timestamps.
        if event.time and event.time >= self._last_time:
            self.last_event_id = event.id
            self._last_time = event.time


class ReconnectPolicy:
    """Delay after clean closes and failures; reset only after stability."""

    def __init__(self, minimum: float = 1.0, maximum: float = 300.0, stable_seconds: float = 60.0) -> None:
        self.minimum = minimum
        self.maximum = maximum
        self.stable_seconds = stable_seconds
        self.attempt = 0

    def delay_after_disconnect(self, connected_seconds: float) -> float:
        if connected_seconds >= self.stable_seconds:
            self.attempt = 0
        self.attempt += 1
        return backoff_delay(self.attempt, self.minimum, self.maximum)


def command_response(payload: Any, command_id: int) -> dict[str, Any] | None:
    """Return a websocket command response for command_id, if this is one."""
    if not isinstance(payload, dict):
        return None
    raw_id = payload.get("commandId", payload.get("command_id"))
    if isinstance(raw_id, bool) or not isinstance(raw_id, int):
        # Accept digit strings, reject bool/float coercion matches.
        if not (isinstance(raw_id, str) and raw_id.isdigit()):
            return None
        raw_id = int(raw_id)
    if raw_id != command_id:
        return None
    return payload


def command_error(payload: dict[str, Any]) -> str | None:
    """Error text if a command response reports failure."""
    status = payload.get("status")
    if status is None:
        for key in ("statusCode", "code", "errorCode"):
            if payload.get(key) is not None:
                status = payload[key]
                break
    if isinstance(status, float) and status.is_integer():
        status = int(status)
    if isinstance(status, str) and status.isdigit():
        status = int(status)
    if isinstance(status, int) and status >= 400:
        return f"websocket command rejected (status {status})"
    if isinstance(status, str) and status.lower() in ("error", "failed", "failure", "denied", "rejected"):
        return f"websocket command rejected (status {status})"
    for key in ("error", "errorMessage", "errors"):
        value = payload.get(key)
        if value:
            return f"websocket command rejected: {value}"
    if str(payload.get("result", "")).lower() in ("error", "failed", "failure", "denied", "rejected"):
        return "websocket command rejected"
    for key in ("success", "ok"):
        value = payload.get(key)
        if value is False or value == 0 or (isinstance(value, str) and value.lower() in ("false", "0")):
            return "websocket command rejected"
    return None


# ---------------------------------------------------------------------------
# Generic devices (all six channel types), alarms, user-defined events
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Device:
    """One XProtect device channel (camera/mic/speaker/metadata/input/output)."""

    id: str
    name: str
    resource_type: str  # cameras | microphones | speakers | metadata | inputs | outputs
    enabled: bool = True
    model: str | None = None
    hardware_id: str | None = None
    gis: dict[str, Any] = field(default_factory=dict)


def _item_name(item: dict[str, Any], fallback: str) -> str:
    return str(
        item.get("displayName") or item.get("name") or item.get("Name") or fallback
    )


def _item_parent_id(item: dict[str, Any]) -> str | None:
    parent = item.get("parent") or {}
    if isinstance(parent, dict):
        found = normalize_id(parent.get("id"))
        if found:
            return found
    relations = item.get("relations") or {}
    if isinstance(relations, dict):
        for key in ("parent", "hardware", "recordingServer"):
            rel = relations.get(key)
            if isinstance(rel, dict) and rel.get("id"):
                return normalize_id(rel["id"])
    return normalize_id(
        item.get("hardwareId") or item.get("parentId") or item.get("recordingServerId")
    )


def parse_devices(payload: Any, resource_type: str) -> list[Device]:
    """Parse a Configuration REST collection for one resource type."""
    devices: list[Device] = []
    seen: set[str] = set()
    for item in _as_list(payload):
        dev_id = normalize_id(item.get("id") or item.get("Id"))
        if not dev_id or dev_id in seen:
            continue
        seen.add(dev_id)
        model = item.get("model") or item.get("deviceModel")
        devices.append(
            Device(
                id=str(dev_id),
                name=_item_name(item, str(dev_id)),
                resource_type=resource_type,
                enabled=_truthy(item.get("enabled"), True),
                model=str(model) if model else None,
                hardware_id=_item_parent_id(item),
                gis=parse_gis_fields(item),
            )
        )
    return devices


def parse_named_items(payload: Any) -> list[dict[str, str]]:
    """[{id, name}] from a collection (alarm states/priorities, sites...)."""
    out: list[dict[str, str]] = []
    seen: set[str] = set()
    for item in _as_list(payload):
        item_id = normalize_id(item.get("id") or item.get("Id"))
        if not item_id or item_id in seen:
            continue
        seen.add(item_id)
        out.append({"id": str(item_id), "name": _item_name(item, str(item_id))})
    return out


# Built-in user-defined-event IDs present on every system that must not
# become buttons (from Milestone's official EventsRestApiPython sample).
DEFAULT_USER_DEFINED_EVENT_IDS = frozenset(
    {
        "85867627-b287-4439-9e55-a63701e1715b",
        "77b1e70d-ba8d-4bb8-9ee8-43b09746d82a",
        "7605f8b0-7f5f-4432-b223-0bb2dc3f1f5c",
    }
)


def parse_user_defined_events(payload: Any) -> list[dict[str, str]]:
    """User-defined events a user created (built-in defaults filtered)."""
    return [
        item
        for item in parse_named_items(payload)
        if item["id"] not in DEFAULT_USER_DEFINED_EVENT_IDS
    ]


def _alarm_source_id(item: dict[str, Any]) -> str | None:
    for key in ("sourceId", "cameraId", "deviceId"):
        if item.get(key):
            return normalize_id(item[key])
    source = item.get("source")
    if isinstance(source, dict):
        return normalize_id(source.get("id") or source.get("sourceId"))
    if isinstance(source, str):
        return normalize_id(source.partition("/")[2] if "/" in source else source)
    return None


def parse_alarms(payload: Any) -> list[dict[str, Any]]:
    """Alarm detail dicts, newest first where a time field exists.

    Field spellings vary by version; read defensively and keep the raw
    item so nothing documented is lost.
    """
    alarms: list[dict[str, Any]] = []
    for item in _as_list(payload):
        alarm_id = normalize_id(item.get("id") or item.get("Id"))
        if not alarm_id:
            continue
        state = item.get("state")
        priority = item.get("priority")
        alarms.append(
            {
                "id": str(alarm_id),
                "name": item.get("name") or item.get("header") or item.get("displayName"),
                "message": item.get("message") or item.get("description"),
                "state": state.get("name") if isinstance(state, dict) else state,
                "state_id": normalize_id(state.get("id")) if isinstance(state, dict) else None,
                "priority": priority.get("name") if isinstance(priority, dict) else priority,
                "priority_id": normalize_id(priority.get("id"))
                if isinstance(priority, dict)
                else None,
                "time": item.get("time")
                or item.get("timestamp")
                or item.get("created")
                or item.get("lastModified"),
                "source_id": _alarm_source_id(item),
                "assigned_to": (
                    item.get("assignedTo", {}).get("displayName")
                    if isinstance(item.get("assignedTo"), dict)
                    else item.get("assignedTo")
                ),
            }
        )
    alarms.sort(key=lambda a: str(a.get("time") or ""), reverse=True)
    return alarms


def open_alarm_count(alarms: list[dict[str, Any]]) -> int:
    """Alarms not in a closed/resolved state."""
    return sum(
        1
        for alarm in alarms
        if str(alarm.get("state") or "").strip().lower()
        not in ("closed", "inactive", "resolved")
    )


def resolve_named_id(
    items: list[dict[str, str]], wanted: str | None
) -> str | None:
    """Match a state/priority/event by ID or by display name (any case)."""
    if not wanted:
        return None
    wanted_id = normalize_id(wanted)
    for item in items:
        if item["id"] == wanted_id:
            return item["id"]
    lowered = str(wanted).strip().lower()
    for item in items:
        if item["name"].strip().lower() == lowered:
            return item["id"]
    return None


def parse_ptz_presets(payload: Any) -> list[dict[str, str]]:
    return parse_named_items(payload)


def parse_ptz_position(payload: Any) -> dict[str, float] | None:
    """{pan, tilt, zoom} from a GetPtzAbsolutePosition task reply."""
    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, dict):
        data = payload if isinstance(payload, dict) else None
    if not isinstance(data, dict):
        return None
    out: dict[str, float] = {}
    for key in ("pan", "tilt", "zoom"):
        value = data.get(key)
        if isinstance(value, bool) or value is None:
            return None
        try:
            out[key] = float(value)
        except (TypeError, ValueError):
            return None
    return out


# ---------------------------------------------------------------------------
# WebRTC SDP role-reversal bridge
#
# Milestone's gateway is the WebRTC offerer: POST session -> offerSDP,
# client PATCHes answerSDP. Home Assistant's frontend is also the
# offerer: it sends an offer and expects an answer. Neither side
# accepts the other's offer, so the integration answers both:
#   - to the frontend: an "answer" built from Milestone's offer
#     (Milestone's ICE credentials/fingerprint/codecs, setup=active)
#   - to Milestone: an "answer" built from the frontend's offer
#     (frontend credentials/fingerprint/codecs, setup=passive)
# Each endpoint then negotiates against the real peer's parameters.
# This is unproven until tested on a real XProtect system.
# ---------------------------------------------------------------------------

def _sdp_sections(sdp: str) -> tuple[list[str], list[list[str]]]:
    lines = [line.rstrip("\r") for line in sdp.replace("\r\n", "\n").split("\n") if line.strip()]
    session: list[str] = []
    sections: list[list[str]] = []
    for line in lines:
        if line.startswith("m="):
            sections.append([line])
        elif sections:
            sections[-1].append(line)
        else:
            session.append(line)
    return session, sections


def _section_mid(section: list[str]) -> str | None:
    for line in section:
        if line.startswith("a=mid:"):
            return line[6:].strip()
    return None


def sdp_answer_from_offer(
    source_offer_sdp: str, other_offer_sdp: str, *, setup: str
) -> str:
    """Build an SDP answer describing the source offerer.

    ``source_offer_sdp`` is the real peer's offer (its credentials,
    fingerprint, codecs and directions are kept); ``other_offer_sdp``
    is the offer being answered (its m-line mids/order are mirrored).
    ``setup`` is the DTLS role written into the answer.
    """
    src_session, src_sections = _sdp_sections(source_offer_sdp)
    _other_session, other_sections = _sdp_sections(other_offer_sdp)
    if not src_sections:
        raise ValueError("source SDP has no media sections")

    out: list[str] = []
    for line in src_session:
        if line.startswith("a=group:BUNDLE"):
            mids = [
                _section_mid(other_sections[i]) or str(i)
                for i in range(min(len(src_sections), len(other_sections)))
            ]
            out.append("a=group:BUNDLE " + " ".join(mids))
        elif line.startswith("a=setup:"):
            out.append(f"a=setup:{setup}")
        else:
            out.append(line)
    if not any(line.startswith("a=setup:") for line in out):
        # DTLS setup usually lives per-section; handled below.
        pass

    for index, section in enumerate(src_sections):
        if index >= len(other_sections):
            # Answer must mirror the offer's m-lines; extra source
            # sections are dropped rather than breaking negotiation.
            break
        other_mid = _section_mid(other_sections[index]) or str(index)
        for line in section:
            if line.startswith("a=mid:"):
                out.append(f"a=mid:{other_mid}")
            elif line.startswith("a=setup:"):
                out.append(f"a=setup:{setup}")
            elif line.startswith("a=candidate:"):
                # Candidates are exchanged separately (trickle ICE).
                continue
            elif line == "a=end-of-candidates":
                continue
            else:
                out.append(line)
        if not any(line.startswith("a=setup:") for line in section):
            out.append(f"a=setup:{setup}")
    # If the source has fewer sections than the offer, pad rejected
    # m-lines so the answer still mirrors the offer.
    for index in range(len(src_sections), len(other_sections)):
        other = other_sections[index]
        m_line = other[0].split()
        if len(m_line) >= 3:
            m_line[1] = "0"
        out.append(" ".join(m_line))
        out.append(f"a=mid:{_section_mid(other) or index}")
    return "\r\n".join(out) + "\r\n"


# -- Playback settings ----------------------------------------------------
# Gateway playback (2023 R3+, GA 2024 R1): session body carries
# playbackTimeNode {playbackTime ISO8601, skipGaps bool, speed number}.
# Speed must be > 0 and <= 32 (no pause, no reverse). Audio in playback
# only at speed exactly 1.0. No mid-session seek/speed change: a new
# session is required (Milestone staff, developer forum, Feb 2026).

PLAYBACK_SPEED_MIN = 0.25
PLAYBACK_SPEED_MAX = 32.0


@dataclass
class PlaybackSettings:
    start_iso: str | None = None  # ISO 8601; None = one hour ago at open
    speed: float = 1.0
    skip_gaps: bool = True

    def validated_speed(self) -> float:
        speed = float(self.speed)
        if not (0 < speed <= PLAYBACK_SPEED_MAX):
            raise ValueError(
                f"playback speed must be > 0 and <= {PLAYBACK_SPEED_MAX:g}"
            )
        return speed

    def session_kwargs(self, default_start_iso: str) -> dict[str, Any]:
        return {
            "playback_time": self.start_iso or default_start_iso,
            "skip_gaps": bool(self.skip_gaps),
            "speed": self.validated_speed(),
        }


def parse_playback_start(value: Any) -> str | None:
    """Normalize a user/service datetime to an ISO 8601 string or None."""
    if value is None:
        return None
    if hasattr(value, "isoformat"):
        text = value.isoformat()
    else:
        text = str(value).strip()
    if not text:
        return None
    text = text.replace(" ", "T", 1) if "T" not in text else text
    from datetime import datetime, timezone

    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError as err:
        raise ValueError(f"not an ISO 8601 time: {value!r}") from err
    if parsed.tzinfo is None:
        # A naive time is read as UTC, never silently as local time.
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.isoformat()


# -- GIS / Smart Map fields ------------------------------------------------
# Configuration items carry gisPoint "POINT (LONGITUDE LATITUDE)" (or
# "POINT EMPTY"), coverageDirection/coverageFieldOfView as fractions of
# a turn, coverageDepth, icon. Proven for camera/microphone/speaker/
# metadata class docs; REST JSON is camelCase.

def parse_gis_point(value: Any) -> tuple[float, float] | None:
    """Return (latitude, longitude) from a WKT POINT, else None."""
    if not isinstance(value, str):
        return None
    match = re.match(
        r"\s*POINT\s*\(\s*(-?\d+(?:\.\d+)?)\s+(-?\d+(?:\.\d+)?)(?:\s+-?\d+(?:\.\d+)?)?\s*\)\s*$",
        value,
        re.IGNORECASE,
    )
    if not match:
        return None
    longitude, latitude = float(match.group(1)), float(match.group(2))
    if not (-90 <= latitude <= 90 and -180 <= longitude <= 180):
        return None
    return latitude, longitude


def parse_gis_fields(item: dict[str, Any]) -> dict[str, Any]:
    """GIS attributes from one configuration item; empty when unset."""
    out: dict[str, Any] = {}
    point = parse_gis_point(item.get("gisPoint") or item.get("GisPoint"))
    if point:
        out["latitude"], out["longitude"] = point
    for src, dst in (
        ("coverageDirection", "coverage_direction"),
        ("coverageFieldOfView", "coverage_field_of_view"),
        ("coverageDepth", "coverage_depth"),
    ):
        value = item.get(src)
        # REST payloads carry these as strings on some versions.
        if isinstance(value, str):
            try:
                value = float(value.replace(",", "."))
            except ValueError:
                value = None
        if isinstance(value, (int, float)):
            out[dst] = float(value)
    return out


# -- WebRTC codec / offer handling -----------------------------------------
# Live/playback WebRTC is H.264 on older gateways; 2025 R3 adds
# MJPEG/H.265 at the gateway (browser playback still unproven). The gateway offer SDP is the ground truth per session:
# detect codecs from rtpmap lines, never assume from the camera model.

def sdp_video_codecs(sdp: str) -> list[str]:
    codecs: list[str] = []
    in_video = False
    for line in sdp.replace("\r\n", "\n").split("\n"):
        if line.startswith("m="):
            in_video = line.startswith("m=video")
        elif in_video and line.startswith("a=rtpmap:"):
            codec = line.split(None, 1)[-1].split("/")[0].strip().upper()
            if codec in ("RTX", "RED", "ULPFEC", "FLEXFEC"):
                continue
            if codec and codec not in codecs:
                codecs.append(codec)
    return codecs


def unwrap_webrtc_sdp(value: Any) -> str:
    """Gateway REST offerSDP may be raw SDP or a JSON-encoded string."""
    text = str(value or "")
    stripped = text.strip()
    if stripped.startswith(("{", '"')):
        try:
            import json as _json

            data = _json.loads(stripped)
            if isinstance(data, str) and data:
                return data
            if isinstance(data, dict) and data.get("sdp"):
                return str(data["sdp"])
        except ValueError:
            pass
    return text


# -- PTZ data-channel messages ---------------------------------------------
# Documented envelope (intro doc + sample code): ApiVersion "1.0".
# jsonrpc 2.0 is the WebSocket *signaling* envelope, not the data
# channel; the sample README snippet showing jsonrpc for PTZ is stale.
# No correlation id: responses match by method only. Ordering of
# commands is not guaranteed by the gateway (Milestone staff), so
# callers must bound continuous moves and repeat stop.

PTZ_MOVE_DIRECTIONS = (
    "home", "upLeft", "up", "upRight", "left", "right",
    "downLeft", "down", "downRight", "zoomIn", "zoomOut",
)


def _ptz_axis(value: Any, name: str) -> int:
    ivalue = int(value)
    if ivalue not in (-1, 0, 1):
        raise ValueError(f"{name} must be -1, 0 or 1")
    return ivalue


def _ptz_speed(value: Any, name: str) -> float:
    fvalue = float(value)
    if not (0.0 <= fvalue <= 1.0):
        raise ValueError(f"{name} must be between 0 and 1")
    return fvalue


def ptz_message(method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
    msg: dict[str, Any] = {
        "ApiVersion": "1.0",
        "type": "request",
        "method": method,
    }
    if params is not None:
        msg["params"] = params
    return msg


def ptz_move_start_message(
    pan: int = 0, tilt: int = 0, zoom: int = 0,
    pan_speed: float = 0.5, tilt_speed: float = 0.5,
    zoom_speed: float = 0.5,
) -> dict[str, Any]:
    if not (pan or tilt or zoom):
        raise ValueError("pan, tilt or zoom must be -1 or 1")
    return ptz_message("ptzMoveStart", {
        "pan": _ptz_axis(pan, "pan"),
        "tilt": _ptz_axis(tilt, "tilt"),
        "zoom": _ptz_axis(zoom, "zoom"),
        "panSpeed": _ptz_speed(pan_speed, "pan_speed"),
        "tiltSpeed": _ptz_speed(tilt_speed, "tilt_speed"),
        "zoomSpeed": _ptz_speed(zoom_speed, "zoom_speed"),
    })


def ptz_move_stop_message() -> dict[str, Any]:
    return ptz_message("ptzMoveStop")


def ptz_move_message(direction: str) -> dict[str, Any]:
    if direction not in PTZ_MOVE_DIRECTIONS:
        raise ValueError(
            f"direction must be one of {', '.join(PTZ_MOVE_DIRECTIONS)}"
        )
    return ptz_message("ptzMove", {"direction": direction})


def parse_ptz_response(raw: Any) -> dict[str, Any] | None:
    """Parse a data-channel response; error casing is unreliable."""
    if isinstance(raw, (bytes, bytearray)):
        raw = raw.decode("utf-8", "replace")
    if isinstance(raw, str):
        try:
            import json as _json

            raw = _json.loads(raw)
        except ValueError:
            return None
    if not isinstance(raw, dict) or raw.get("type") != "response":
        return None
    return {
        "method": str(raw.get("method") or ""),
        "success": bool(raw.get("success")),
        "data": raw.get("data"),
        "error": raw.get("error"),
    }


def parse_stream_codecs(payload: Any) -> list[str]:
    """Configured stream codecs from a camera settings payload.

    Shape (forum-confirmed): {"stream": [{"codec": "h264"}, ...]}.
    Values jpeg/h264/h265; unknown values pass through uppercased,
    missing data yields [] so callers show "Unknown", never a guess.
    Configured codec can differ from the live stream; the WebRTC
    offer SDP (sdp_video_codecs) is the ground truth per session.
    """
    codecs: list[str] = []
    data = payload.get("data", payload) if isinstance(payload, dict) else {}
    streams = data.get("stream") or data.get("streams") if isinstance(data, dict) else None
    if not isinstance(streams, list):
        return codecs
    for stream in streams:
        if not isinstance(stream, dict):
            continue
        codec = stream.get("codec") or stream.get("Codec")
        if codec:
            name = str(codec).strip().upper().replace(".", "")
            if name and name not in codecs:
                codecs.append(name)
    return codecs
