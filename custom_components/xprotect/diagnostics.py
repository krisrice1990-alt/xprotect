"""Diagnostics download for XProtect Connect.

Settings -> Devices & services -> XProtect Connect -> three-dot menu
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
_SECRET_KEYS = {CONF_HOST, CONF_USERNAME, CONF_PASSWORD}


def _redact(data: dict[str, Any], secrets: list[str | None]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in data.items():
        if key in _SECRET_KEYS:
            out[key] = REDACTED
        elif isinstance(value, str):
            out[key] = scrub(value, secrets)
        else:
            out[key] = value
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
    snap = dict(snapshot)
    if isinstance(snap.get("last_error"), str):
        snap["last_error"] = scrub(snap["last_error"], secrets)
    return {
        "integration": {
            "domain": DOMAIN,
            "version": VERSION,
            "home_assistant_version": home_assistant_version,
            "credentials": "stored in config entry only; redacted here",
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
    coordinator = hass.data.get(DOMAIN, {}).get(entry.entry_id)
    snapshot = coordinator.debug_snapshot() if coordinator is not None else {}
    return build_diagnostics_payload(
        home_assistant_version=getattr(hass.config, "version", None),
        config_data=dict(entry.data),
        config_options=dict(entry.options),
        snapshot=snapshot,
    )
