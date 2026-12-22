"""Config flow for XProtect."""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

import voluptuous as vol
from homeassistant import config_entries
from homeassistant.core import callback
from homeassistant.data_entry_flow import FlowResult
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    BooleanSelector,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

try:
    from homeassistant.helpers.selector import (
        SelectSelector,
        SelectSelectorConfig,
        SelectSelectorMode,
    )
except ImportError:  # pragma: no cover - very old HA
    SelectSelector = SelectSelectorConfig = SelectSelectorMode = None  # type: ignore

from .backup import async_clear_snapshots, async_load_snapshots

from .api import (
    XProtectAuthError,
    XProtectClient,
    XProtectConnectionError,
    XProtectGatewayError,
)
from .const import (
    CONF_HOST,
    CONF_PASSWORD,
    CONF_PORT,
    CONF_SITE_ID,
    CONF_SYSTEM_ID,
    CONF_USERNAME,
    CONF_USE_SSL,
    CONF_VERIFY_SSL,
    DEFAULT_MOTION_OFF_DELAY,
    DEFAULT_PORT,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
)

_LOGGER = logging.getLogger(__name__)
from .protocol import canonical_host, endpoint_identity, normalize_id

_FLOW_STATE = f"{DOMAIN}_config_flow_state"
_RESERVATION_SECONDS = 30


def _schema(defaults: dict[str, Any] | None = None) -> vol.Schema:
    d = defaults or {}
    return vol.Schema(
        {
            vol.Required(CONF_HOST, default=d.get(CONF_HOST, "")): TextSelector(),
            vol.Required(
                CONF_PORT, default=d.get(CONF_PORT, DEFAULT_PORT)
            ): NumberSelector(
                NumberSelectorConfig(min=1, max=65535, mode=NumberSelectorMode.BOX)
            ),
            vol.Required(
                CONF_USERNAME, default=d.get(CONF_USERNAME, "")
            ): TextSelector(),
            vol.Required(CONF_PASSWORD): TextSelector(
                TextSelectorConfig(type=TextSelectorType.PASSWORD)
            ),
            vol.Required(
                CONF_USE_SSL, default=d.get(CONF_USE_SSL, True)
            ): BooleanSelector(),
            vol.Required(
                CONF_VERIFY_SSL, default=d.get(CONF_VERIFY_SSL, True)
            ): BooleanSelector(),
        }
    )


def _normalize_input(data: dict[str, Any]) -> dict[str, Any]:
    out = dict(data)
    out[CONF_HOST] = canonical_host(out.get(CONF_HOST, ""))
    port = int(out[CONF_PORT])
    if isinstance(out[CONF_PORT], bool) or not 1 <= port <= 65535:
        raise ValueError("invalid port")
    out[CONF_PORT] = port
    out[CONF_USERNAME] = str(out.get(CONF_USERNAME, "")).strip()
    if not out[CONF_USERNAME] or not out.get(CONF_PASSWORD):
        raise ValueError("username/password required")
    out[CONF_USE_SSL] = bool(out.get(CONF_USE_SSL, True))
    out[CONF_VERIFY_SSL] = bool(out.get(CONF_VERIFY_SSL, True))
    return out


def _entry_system_id(entry: Any) -> str | None:
    if entry.data.get(CONF_SYSTEM_ID):
        return str(entry.data[CONF_SYSTEM_ID])
    unique = entry.unique_id if isinstance(entry.unique_id, str) else ""
    if unique.startswith(("site:", "host:")):
        return unique
    if unique and ":" not in unique:
        return f"site:{normalize_id(unique)}"
    try:
        return endpoint_identity(entry.data.get(CONF_HOST, ""))
    except Exception:
        return None


def _entry_site_id(entry: Any) -> str | None:
    if entry.data.get(CONF_SITE_ID):
        return normalize_id(entry.data[CONF_SITE_ID])
    system = _entry_system_id(entry) or ""
    return system[5:] if system.startswith("site:") else None


async def _resolve(host: str) -> set[str]:
    try:
        infos = await asyncio.get_running_loop().getaddrinfo(host, None)
    except Exception:
        return set()
    addresses = set()
    for info in infos:
        if not info or len(info) <= 4 or not info[4]:
            continue
        raw = str(info[4][0]).lower()
        try:
            import ipaddress
            addr = ipaddress.ip_address(raw)
            if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped:
                addr = addr.ipv4_mapped
            addresses.add(addr.compressed.lower())
        except ValueError:
            addresses.add(raw)
    return addresses


class XProtectConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    VERSION = 2

    def _flow_state(self) -> dict[str, Any]:
        return self.hass.data.setdefault(
            _FLOW_STATE, {"lock": asyncio.Lock(), "reservations": {}}
        )

    async def _async_validate(self, data: dict[str, Any]) -> dict[str, Any]:
        client = XProtectClient(
            async_get_clientsession(self.hass),
            data[CONF_HOST],
            int(data[CONF_PORT]),
            data[CONF_USERNAME],
            data[CONF_PASSWORD],
            use_ssl=data.get(CONF_USE_SSL, True),
            verify_ssl=data.get(CONF_VERIFY_SSL, True),
        )
        return await client.async_validate()

    async def _async_is_duplicate(
        self,
        *,
        host: str,
        system_id: str | None = None,
        site_id: str | None = None,
        exclude_entry_id: str | None = None,
    ) -> bool:
        """Duplicate by system/site/canonical host/resolved address.

        Port and SSL variants of the same host count as the same system
        when no site ID proves otherwise.
        """
        state = self._flow_state()
        now = time.monotonic()
        reservations = {
            key: expiry
            for key, expiry in state["reservations"].items()
            if expiry > now
        }
        state["reservations"] = reservations
        identities = {endpoint_identity(host)}
        if system_id:
            identities.add(system_id)
        if site_id:
            identities.add(f"site:{normalize_id(site_id)}")
        # Reservations bridge create-entry visibility for new entries;
        # reconfigure/reauth of an existing entry is checked against
        # entries themselves (the flow lock serializes submits).
        if exclude_entry_id is None and identities & set(reservations):
            return True
        addresses = await _resolve(host)
        for entry in self.hass.config_entries.async_entries(DOMAIN):
            if exclude_entry_id and entry.entry_id == exclude_entry_id:
                continue
            if system_id and _entry_system_id(entry) == system_id:
                return True
            if site_id and _entry_site_id(entry) == normalize_id(site_id):
                return True
            try:
                other_host = canonical_host(entry.data.get(CONF_HOST, ""))
            except Exception:
                continue
            if other_host == host:
                return True
            if addresses and addresses & await _resolve(other_host):
                return True
        return False

    def _reserve(self, identities: set[str]) -> None:
        expiry = time.monotonic() + _RESERVATION_SECONDS
        reservations = self._flow_state()["reservations"]
        for identity in identities:
            reservations[identity] = expiry

    def _release_reservation(
        self, data: dict[str, Any], info: dict[str, Any] | None
    ) -> None:
        reservations = self._flow_state()["reservations"]
        identities = {endpoint_identity(data[CONF_HOST]), data.get(CONF_SYSTEM_ID)}
        if info:
            identities.add(info.get("system_id"))
        for identity in identities:
            if identity:
                reservations.pop(identity, None)

    async def _async_submit(
        self,
        user_input: dict[str, Any],
        *,
        existing_entry: Any | None = None,
        credentials_only: bool = False,
    ) -> tuple[dict[str, Any] | None, dict[str, Any] | None, str | None]:
        """Validate under a flow lock. Returns (data, info, error_key)."""
        async with self._flow_state()["lock"]:
            try:
                if credentials_only and existing_entry is not None:
                    merged = {
                        **existing_entry.data,
                        CONF_USERNAME: user_input.get(CONF_USERNAME, ""),
                        CONF_PASSWORD: user_input.get(CONF_PASSWORD, ""),
                    }
                    data = _normalize_input(merged)
                else:
                    data = _normalize_input(user_input)
            except Exception:
                return None, None, "invalid_host"
            exclude = existing_entry.entry_id if existing_entry else None
            if await self._async_is_duplicate(
                host=data[CONF_HOST], exclude_entry_id=exclude
            ):
                return None, None, "already_configured"
            try:
                info = await self._async_validate(data)
            except XProtectAuthError:
                return None, None, "invalid_auth"
            except XProtectConnectionError:
                return None, None, "cannot_connect"
            except XProtectGatewayError as err:
                text = str(err).lower()
                if "no cameras" in text or "disabled" in text:
                    return None, None, "no_cameras"
                if "invalid host" in text:
                    return None, None, "invalid_host"
                return None, None, "no_gateway"
            except Exception:
                _LOGGER.exception("Unexpected XProtect setup error")
                return None, None, "unknown"
            site_id = info.get("site_id")
            # Reconfigure/reauth must stay on the same system when both
            # site IDs are known.
            if existing_entry is not None:
                old_site = _entry_site_id(existing_entry)
                if old_site and site_id and old_site != normalize_id(site_id):
                    return None, None, "wrong_system"
            if await self._async_is_duplicate(
                host=data[CONF_HOST],
                system_id=info.get("system_id"),
                site_id=site_id,
                exclude_entry_id=exclude,
            ):
                return None, None, "already_configured"
            if existing_entry is not None and _entry_system_id(existing_entry):
                # Preserve entity identity across host/site changes.
                data[CONF_SYSTEM_ID] = _entry_system_id(existing_entry)
            else:
                data[CONF_SYSTEM_ID] = info["system_id"]
            if site_id:
                data[CONF_SITE_ID] = site_id
            self._reserve(
                {
                    endpoint_identity(data[CONF_HOST]),
                    data[CONF_SYSTEM_ID],
                    info["system_id"],
                }
            )
            return data, info, None

    async def _async_update_and_reload_if_needed(self, entry: Any, data: dict[str, Any]) -> None:
        self.hass.config_entries.async_update_entry(entry, data=data)
        state = str(getattr(entry, "state", "")).lower()
        # Loaded entries reload via the update listener (single reload).
        # Failed/not-loaded entries may have no live listener path, so
        # reload explicitly; reauth after a password change is exactly
        # that case.
        if state != "loaded" and not state.endswith(".loaded"):
            # Schedule, never await: async_reload aborts in-progress
            # reauth flows (including this one) and can raise for
            # non-recoverable states after data is already saved.
            self.hass.config_entries.async_schedule_reload(entry.entry_id)

    async def _async_restorable_snapshots(self) -> dict[str, Any]:
        """Saved snapshots whose system is not already configured."""
        snapshots = await async_load_snapshots(self.hass)
        configured_systems = set()
        configured_hosts = set()
        for entry in self.hass.config_entries.async_entries(DOMAIN):
            system_id = _entry_system_id(entry)
            if system_id:
                configured_systems.add(system_id)
            try:
                configured_hosts.add(
                    canonical_host(entry.data.get(CONF_HOST, ""))
                )
            except Exception:
                pass
        restorable = {}
        for key, snapshot in snapshots.items():
            data = snapshot.get("data") or {}
            if data.get(CONF_SYSTEM_ID) in configured_systems:
                continue
            try:
                if canonical_host(data.get(CONF_HOST, "")) in configured_hosts:
                    continue
            except Exception:
                continue
            restorable[key] = snapshot
        return restorable

    async def async_step_restore_menu(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        return self.async_show_menu(
            step_id="restore_menu",
            menu_options=["restore", "user_new", "delete_saved"],
        )

    async def async_step_delete_saved(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Delete saved settings from inside setup.

        This is the clear path that still works after a restart with
        no XProtect entry loaded (the clear service only exists while
        the integration is loaded).
        """
        if user_input is None:
            return self.async_show_form(
                step_id="delete_saved", data_schema=vol.Schema({}), errors={}
            )
        await async_clear_snapshots(self.hass)
        self._restore_snapshots = {}
        return await self.async_step_user_new()

    async def async_step_user_new(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        return self.async_show_form(
            step_id="user", data_schema=_schema(), errors={}
        )

    async def async_step_restore(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        snapshots = getattr(self, "_restore_snapshots", None)
        if snapshots is None:
            snapshots = await self._async_restorable_snapshots()
            self._restore_snapshots = snapshots
        if not snapshots:
            return await self.async_step_user_new()
        errors: dict[str, str] = {}
        if user_input is not None:
            snapshot = snapshots.get(str(user_input.get("restore_choice", "")))
            if snapshot is not None:
                data, info, error = await self._async_submit(
                    dict(snapshot["data"])
                )
                if not error and data is not None and info is not None:
                    saved_data = snapshot["data"]
                    saved_system = saved_data.get(CONF_SYSTEM_ID)
                    saved_site = saved_data.get(CONF_SITE_ID)
                    wrong_system = bool(
                        saved_system
                        and info.get("system_id")
                        and str(saved_system) != str(info["system_id"])
                    ) or bool(
                        saved_site
                        and info.get("site_id")
                        and normalize_id(saved_site)
                        != normalize_id(info["site_id"])
                    )
                    if wrong_system:
                        # The saved address now answers as a different
                        # system. Do not create an entry carrying the
                        # saved title/options. Keep the snapshot: its
                        # login may still belong to the original system
                        # at a new address, and the user can delete it
                        # explicitly from the restore menu.
                        self._release_reservation(data, info)
                        return self.async_show_form(
                            step_id="user",
                            data_schema=_schema(snapshot["data"]),
                            errors={"base": "restore_wrong_system"},
                        )
                if error == "already_configured":
                    return self.async_abort(reason="already_configured")
                if error:
                    # Saved settings no longer work: fall through to
                    # the manual form prefilled (password retyped)
                    # instead of dead-ending.
                    return self.async_show_form(
                        step_id="user",
                        data_schema=_schema(snapshot["data"]),
                        errors={"base": error},
                    )
                assert data is not None
                await self.async_set_unique_id(data[CONF_SYSTEM_ID])
                self._abort_if_unique_id_configured()
                return self.async_create_entry(
                    title=snapshot.get("title")
                    or f"XProtect ({data[CONF_HOST]})",
                    data=data,
                    options=dict(snapshot.get("options") or {}),
                )
            errors["base"] = "unknown"
        options = [
            {
                "value": key,
                "label": "{} ({})".format(
                    snapshot.get("title") or "XProtect",
                    (snapshot.get("data") or {}).get(CONF_HOST, ""),
                ),
            }
            for key, snapshot in snapshots.items()
        ]
        return self.async_show_form(
            step_id="restore",
            data_schema=vol.Schema(
                {
                    vol.Required("restore_choice"): SelectSelector(
                        SelectSelectorConfig(
                            options=options, mode=SelectSelectorMode.DROPDOWN
                        )
                    )
                }
            ),
            errors=errors,
        )

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        errors: dict[str, str] = {}
        if user_input is None:
            self._restore_snapshots = await self._async_restorable_snapshots()
            if self._restore_snapshots:
                return await self.async_step_restore_menu()
        if user_input is not None:
            data, _info, error = await self._async_submit(user_input)
            if error:
                if error == "already_configured":
                    return self.async_abort(reason="already_configured")
                errors["base"] = error
            else:
                assert data is not None
                await self.async_set_unique_id(data[CONF_SYSTEM_ID])
                self._abort_if_unique_id_configured()
                return self.async_create_entry(
                    title=f"XProtect ({data[CONF_HOST]})", data=data
                )
        return self.async_show_form(
            step_id="user", data_schema=_schema(user_input), errors=errors
        )

    async def async_step_reauth(
        self, entry_data: dict[str, Any]
    ) -> FlowResult:
        self._reauth_entry = self.hass.config_entries.async_get_entry(
            self.context["entry_id"]
        )
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        errors: dict[str, str] = {}
        entry = self._reauth_entry
        if user_input is not None:
            data, _info, error = await self._async_submit(
                user_input, existing_entry=entry, credentials_only=True
            )
            if error:
                errors["base"] = error
            else:
                await self._async_update_and_reload_if_needed(entry, data)
                return self.async_abort(reason="reauth_successful")
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_USERNAME, default=entry.data.get(CONF_USERNAME, "")
                    ): TextSelector(),
                    vol.Required(CONF_PASSWORD): TextSelector(
                        TextSelectorConfig(type=TextSelectorType.PASSWORD)
                    ),
                }
            ),
            errors=errors,
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        entry = self.hass.config_entries.async_get_entry(self.context["entry_id"])
        errors: dict[str, str] = {}
        if user_input is not None:
            data, _info, error = await self._async_submit(
                user_input, existing_entry=entry
            )
            if error:
                errors["base"] = error
            else:
                await self._async_update_and_reload_if_needed(entry, data)
                return self.async_abort(reason="reconfigure_successful")
        return self.async_show_form(
            step_id="reconfigure",
            data_schema=_schema(entry.data),
            errors=errors,
        )

    @staticmethod
    @callback
    def async_get_options_flow(
        config_entry: config_entries.ConfigEntry,
    ) -> config_entries.OptionsFlow:
        return XProtectOptionsFlow(config_entry)


class XProtectOptionsFlow(config_entries.OptionsFlow):
    def __init__(self, config_entry: config_entries.ConfigEntry) -> None:
        self._entry = config_entry

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        if user_input is not None:
            return self.async_create_entry(
                title="",
                data={
                    "scan_interval": min(max(int(user_input["scan_interval"]), 60), 3600),
                    "motion_off_delay": min(max(int(user_input["motion_off_delay"]), 5), 600),
                },
            )
        options = self._entry.options
        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        "scan_interval",
                        default=options.get("scan_interval", DEFAULT_SCAN_INTERVAL),
                    ): NumberSelector(
                        NumberSelectorConfig(
                            min=60, max=3600, mode=NumberSelectorMode.BOX
                        )
                    ),
                    vol.Required(
                        "motion_off_delay",
                        default=options.get(
                            "motion_off_delay", DEFAULT_MOTION_OFF_DELAY
                        ),
                    ): NumberSelector(
                        NumberSelectorConfig(
                            min=5, max=600, mode=NumberSelectorMode.BOX
                        )
                    ),
                }
            ),
        )
