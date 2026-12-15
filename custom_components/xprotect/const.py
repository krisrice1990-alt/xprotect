"""Constants for XProtect Connect."""

DOMAIN = "xprotect"
VERSION = "0.1.1"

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
MAX_RESPONSE_BYTES = 5 * 1024 * 1024
WS_COMMAND_TIMEOUT = 15
WS_STABLE_SECONDS = 60
