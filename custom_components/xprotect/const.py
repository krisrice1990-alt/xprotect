"""Constants for XProtect."""

DOMAIN = "xprotect"
VERSION = "0.3.3"

CONF_HOST = "host"
CONF_PORT = "port"
CONF_USERNAME = "username"
CONF_PASSWORD = "password"
CONF_USE_SSL = "use_ssl"
CONF_VERIFY_SSL = "verify_ssl"
CONF_SYSTEM_ID = "system_id"
CONF_SITE_ID = "site_id"

DEFAULT_PORT = 443
DEFAULT_SCAN_INTERVAL = 300  # camera list / alarm refresh, seconds
DEFAULT_MOTION_OFF_DELAY = 30  # seconds, if no Motion Stopped event
REQUEST_TIMEOUT = 15
TOKEN_SAFETY_MARGIN = 60  # refresh this many seconds before expiry
WS_RECONNECT_MIN = 1
WS_RECONNECT_MAX = 300

EVENT_TYPE = "xprotect_event"
SERVICE_GOTO_PTZ_PRESET = "goto_ptz_preset"
SERVICE_SET_PTZ_ABSOLUTE_POSITION = "set_ptz_absolute_position"
SERVICE_GET_PTZ_ABSOLUTE_POSITION = "get_ptz_absolute_position"
SERVICE_TRIGGER_USER_DEFINED_EVENT = "trigger_user_defined_event"
SERVICE_GET_STORED_EVENTS = "get_stored_events"
SERVICE_ACKNOWLEDGE_ALARM = "acknowledge_alarm"
SERVICE_CLOSE_ALARM = "close_alarm"
SERVICE_UPDATE_ALARM = "update_alarm"
SERVICE_TRIGGER_ALARM = "trigger_alarm"
SERVICE_CREATE_BOOKMARK = "create_bookmark"
SERVICE_CREATE_EVIDENCE_LOCK = "create_evidence_lock"
SERVICE_SET_PLAYBACK = "set_playback"
SERVICE_PTZ_MOVE_START = "ptz_move_start"
SERVICE_PTZ_MOVE_STOP = "ptz_move_stop"
SERVICE_PTZ_MOVE = "ptz_move"
SERVICE_CLEAR_SETTINGS_BACKUP = "clear_settings_backup"
ALL_SERVICES = (
    SERVICE_GOTO_PTZ_PRESET,
    SERVICE_SET_PTZ_ABSOLUTE_POSITION,
    SERVICE_GET_PTZ_ABSOLUTE_POSITION,
    SERVICE_TRIGGER_USER_DEFINED_EVENT,
    SERVICE_GET_STORED_EVENTS,
    SERVICE_ACKNOWLEDGE_ALARM,
    SERVICE_CLOSE_ALARM,
    SERVICE_UPDATE_ALARM,
    SERVICE_TRIGGER_ALARM,
    SERVICE_CREATE_BOOKMARK,
    SERVICE_CREATE_EVIDENCE_LOCK,
    SERVICE_SET_PLAYBACK,
    SERVICE_PTZ_MOVE_START,
    SERVICE_PTZ_MOVE_STOP,
    SERVICE_PTZ_MOVE,
    SERVICE_CLEAR_SETTINGS_BACKUP,
)
# The six XProtect device channel types under a hardware unit.
DEVICE_RESOURCE_TYPES = (
    "cameras",
    "microphones",
    "speakers",
    "metadata",
    "inputs",
    "outputs",
)
# Config REST collection names. Inputs are "inputEvents" in the API,
# not "inputs" (verified against Milestone docs/forum, Dec 2026).
DEVICE_ENDPOINTS = {
    "cameras": "cameras",
    "microphones": "microphones",
    "speakers": "speakers",
    "metadata": "metadata",
    "inputs": "inputEvents",
    "outputs": "outputs",
}
MAX_RESPONSE_BYTES = 5 * 1024 * 1024
WS_COMMAND_TIMEOUT = 15
WS_STABLE_SECONDS = 60
