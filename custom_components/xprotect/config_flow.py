"""Config flow for XProtect Connect."""

from __future__ import annotations

import logging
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
    CONF_USERNAME,
    CONF_USE_SSL,
    CONF_VERIFY_SSL,
    DEFAULT_MOTION_OFF_DELAY,
    DEFAULT_PORT,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
)

_LOGGER = logging.getLogger(__name__)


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


class XProtectConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    VERSION = 1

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

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            user_input[CONF_PORT] = int(user_input[CONF_PORT])
            try:
                info = await self._async_validate(user_input)
            except XProtectAuthError:
                errors["base"] = "invalid_auth"
            except XProtectConnectionError:
                errors["base"] = "cannot_connect"
            except XProtectGatewayError:
                errors["base"] = "no_gateway"
            except Exception:  # noqa: BLE001 - flow must not crash
                _LOGGER.exception("Unexpected XProtect setup error")
                errors["base"] = "unknown"
            else:
                unique_id = info.get("site_id") or (
                    f"{user_input[CONF_HOST]}:{user_input[CONF_PORT]}"
                )
                await self.async_set_unique_id(unique_id)
                self._abort_if_unique_id_configured()
                return self.async_create_entry(
                    title=f"XProtect ({user_input[CONF_HOST]})", data=user_input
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
            data = {**entry.data, **user_input}
            data[CONF_PORT] = int(data[CONF_PORT])
            try:
                await self._async_validate(data)
            except XProtectAuthError:
                errors["base"] = "invalid_auth"
            except XProtectConnectionError:
                errors["base"] = "cannot_connect"
            except XProtectGatewayError:
                errors["base"] = "no_gateway"
            else:
                return self.async_update_reload_and_abort(entry, data=data)
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=_schema(entry.data),
            errors=errors,
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        entry = self.hass.config_entries.async_get_entry(self.context["entry_id"])
        errors: dict[str, str] = {}
        if user_input is not None:
            user_input[CONF_PORT] = int(user_input[CONF_PORT])
            try:
                await self._async_validate(user_input)
            except XProtectAuthError:
                errors["base"] = "invalid_auth"
            except XProtectConnectionError:
                errors["base"] = "cannot_connect"
            except XProtectGatewayError:
                errors["base"] = "no_gateway"
            else:
                return self.async_update_reload_and_abort(entry, data=user_input)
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
                    "scan_interval": int(user_input["scan_interval"]),
                    "motion_off_delay": int(user_input["motion_off_delay"]),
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
