"""Diagnostics download for XProtect.

Settings -> Devices & services -> XProtect -> three-dot menu
-> Download diagnostics. Host, username and password are always
redacted, including inside error text. Pure payload builder so
redaction is unit-testable without Home Assistant.
"""

from __future__ import annotations

from typing import Any

try:
    from .const import CONF_HOST, CONF_PASSWORD, CONF_USERNAME, DOMAIN, VERSION
    from .protocol import scrub
except ImportError:  # pragma: no cover - standalone tests
    from const import CONF_HOST, CONF_PASSWORD, CONF_USERNAME, DOMAIN, VERSION  # type: ignore
    from protocol import scrub  # type: ignore

try:
    from homeassistant.config_entries import ConfigEntry
    from homeassistant.core import HomeAssistant
except ImportError:  # pragma: no cover
    ConfigEntry = Any  # type: ignore
    HomeAssistant = Any  # type: ignore

REDACTED = "**REDACTED**"
_SECRET_KEYS = {CONF_HOST, CONF_USERNAME, CONF_PASSWORD, "token", "access_token", "authorization", "system_id", "site_id"}


def _redact_value(value: Any, secrets: list[str]) -> Any:
    if isinstance(value, str):
        return scrub(value, secrets)
    if isinstance(value, dict):
        return _redact(value, secrets)
    if isinstance(value, (list, tuple)):
        return [_redact_value(item, secrets) for item in value]
    return value


def _redact(data: dict[str, Any], secrets: list[str]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in data.items():
        clean_key = scrub(str(key), secrets) or str(key)
        if str(key).lower() in _SECRET_KEYS:
            out[clean_key] = REDACTED
        else:
            out[clean_key] = _redact_value(value, secrets)
    return out


def build_diagnostics_payload(
    *,
    home_assistant_version: str | None,
    config_data: dict[str, Any],
    config_options: dict[str, Any],
    snapshot: dict[str, Any],
) -> dict[str, Any]:
    secrets = [
        config_data.get(CONF_HOST),
        config_data.get(CONF_USERNAME),
        config_data.get(CONF_PASSWORD),
    ]
    secrets = [s for s in secrets if isinstance(s, str) and s]
    snap = _redact(dict(snapshot), secrets)
    return {
        "integration": {
            "domain": DOMAIN,
            "version": VERSION,
            "home_assistant_version": home_assistant_version,
            "credentials": "stored in the config entry and the settings "
            "backup (.storage); redacted here",
        },
        "config_entry": {
            "data": _redact(dict(config_data), secrets),
            "options": _redact(dict(config_options), secrets),
        },
        "connection": snap,
    }


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: ConfigEntry
) -> dict[str, Any]:
    coordinator = getattr(entry, "runtime_data", None)
    snapshot = coordinator.debug_snapshot() if coordinator is not None else {}
    return build_diagnostics_payload(
        home_assistant_version=getattr(hass.config, "version", None),
        config_data=dict(entry.data),
        config_options=dict(entry.options),
        snapshot=snapshot,
    )
