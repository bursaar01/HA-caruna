"""Config flow for the Caruna+ integration."""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any

import voluptuous as vol
from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlowWithReload,
)
from homeassistant.const import CONF_PASSWORD, CONF_SCAN_INTERVAL, CONF_USERNAME
from homeassistant.core import callback

from .api import (
    Account,
    CarunaPlusAuthError,
    CarunaPlusClient,
    CarunaPlusConnectionError,
    CarunaPlusError,
    MeteringPoint,
)
from .const import (
    BACKFILL_ALL,
    BACKFILL_DISABLED,
    BACKFILL_RECENT,
    CONF_ASSET_ID,
    CONF_BACKFILL_ATTEMPTED,
    CONF_BACKFILL_COMPLETED,
    CONF_BACKFILL_DAYS,
    CONF_BACKFILL_MODE,
    CONF_CUSTOMER_ID,
    CONF_GSRN,
    DEFAULT_BACKFILL_DAYS,
    DEFAULT_SCAN_INTERVAL_MINUTES,
    DOMAIN,
    MAX_BACKFILL_DAYS,
    MAX_SCAN_INTERVAL_MINUTES,
    MIN_SCAN_INTERVAL_MINUTES,
)

_LOGGER = logging.getLogger(__name__)

CREDENTIALS_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_USERNAME): str,
        vol.Required(CONF_PASSWORD): str,
        vol.Optional(CONF_BACKFILL_MODE, default=BACKFILL_DISABLED): vol.In(
            {
                BACKFILL_DISABLED: "Disabled",
                BACKFILL_RECENT: "Recent days",
                BACKFILL_ALL: "All available history",
            }
        ),
        vol.Optional(CONF_BACKFILL_DAYS, default=DEFAULT_BACKFILL_DAYS): vol.All(
            vol.Coerce(int), vol.Range(min=1, max=MAX_BACKFILL_DAYS)
        ),
    }
)


def _point_label(point: MeteringPoint, index: int) -> str:
    """Return a UI label that keeps the full GSRN out of sight."""
    return f"Metering point {index + 1} (****{point.gsrn[-4:]})"


class CarunaPlusConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a Caruna+ config flow."""

    VERSION = 1

    def __init__(self) -> None:
        """Initialize flow state."""
        self._credentials: dict[str, str] = {}
        self._account: Account | None = None
        self._backfill_mode = BACKFILL_DISABLED
        self._backfill_days = DEFAULT_BACKFILL_DAYS

    @staticmethod
    @callback
    def async_get_options_flow(
        config_entry: ConfigEntry,
    ) -> CarunaPlusOptionsFlow:
        """Return the options flow handler."""
        return CarunaPlusOptionsFlow()

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Collect credentials, validate the account, discover metering points."""
        errors: dict[str, str] = {}

        if user_input is not None:
            account = await self._async_validate(user_input, errors)
            if account is not None:
                self._credentials = {
                    CONF_USERNAME: user_input[CONF_USERNAME],
                    CONF_PASSWORD: user_input[CONF_PASSWORD],
                }
                self._account = account
                self._backfill_mode = user_input.get(
                    CONF_BACKFILL_MODE, BACKFILL_DISABLED
                )
                self._backfill_days = user_input.get(
                    CONF_BACKFILL_DAYS, DEFAULT_BACKFILL_DAYS
                )
                if not account.metering_points:
                    errors["base"] = "no_metering_points"
                elif len(account.metering_points) == 1:
                    return await self._async_finish_entry(account.metering_points[0])
                else:
                    return await self.async_step_metering_point()

        return self.async_show_form(
            step_id="user", data_schema=CREDENTIALS_SCHEMA, errors=errors
        )

    async def async_step_metering_point(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Let the user pick one of several discovered metering points."""
        assert self._account is not None
        points = self._account.metering_points

        if user_input is not None:
            selected = next(p for p in points if p.gsrn == user_input[CONF_GSRN])
            return await self._async_finish_entry(selected)

        return self.async_show_form(
            step_id="metering_point",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_GSRN): vol.In(
                        {
                            p.gsrn: _point_label(p, index)
                            for index, p in enumerate(points)
                        }
                    )
                }
            ),
        )

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Handle a reauthentication request for an existing entry."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Validate fresh credentials and store them on the existing entry."""
        errors: dict[str, str] = {}
        entry = self.hass.config_entries.async_get_entry(self.context["entry_id"])
        assert entry is not None

        if user_input is not None:
            account = await self._async_validate(user_input, errors)
            if account is not None:
                return self.async_update_reload_and_abort(
                    entry,
                    data={
                        **entry.data,
                        CONF_USERNAME: user_input[CONF_USERNAME],
                        CONF_PASSWORD: user_input[CONF_PASSWORD],
                    },
                )

        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_USERNAME,
                        description={"suggested_value": entry.data[CONF_USERNAME]},
                    ): str,
                    vol.Required(CONF_PASSWORD): str,
                }
            ),
            errors=errors,
        )

    async def _async_validate(
        self, user_input: Mapping[str, Any], errors: dict[str, str]
    ) -> Account | None:
        """Validate credentials via the client boundary and map form errors."""
        client = CarunaPlusClient(user_input[CONF_USERNAME], user_input[CONF_PASSWORD])
        try:
            return await client.async_validate_account()
        except CarunaPlusAuthError:
            errors["base"] = "invalid_auth"
        except CarunaPlusConnectionError:
            errors["base"] = "cannot_connect"
        except CarunaPlusError as err:
            _LOGGER.warning("Caruna+ account validation failed: %s", err)
            errors["base"] = "unknown"
        except Exception:
            _LOGGER.exception("Unexpected error while validating the Caruna+ account")
            errors["base"] = "unknown"
        finally:
            await client.async_close()
        return None

    async def _async_finish_entry(self, point: MeteringPoint) -> ConfigFlowResult:
        """Create the config entry for one metering point."""
        assert self._account is not None
        await self.async_set_unique_id(point.gsrn)
        self._abort_if_unique_id_configured()

        title = "Caruna+"
        if len(self._account.metering_points) > 1:
            title = f"Caruna+ (****{point.gsrn[-4:]})"

        return self.async_create_entry(
            title=title,
            data={
                CONF_USERNAME: self._credentials[CONF_USERNAME],
                CONF_PASSWORD: self._credentials[CONF_PASSWORD],
                CONF_CUSTOMER_ID: point.customer_id,
                CONF_ASSET_ID: point.asset_id,
                CONF_GSRN: point.gsrn,
            },
            options={
                CONF_BACKFILL_MODE: self._backfill_mode,
                CONF_BACKFILL_DAYS: self._backfill_days,
            },
        )


class CarunaPlusOptionsFlow(OptionsFlowWithReload):
    """Handle Caruna+ options."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Manage polling and automatic backfill options."""
        current_mode = self.config_entry.options.get(
            CONF_BACKFILL_MODE, BACKFILL_DISABLED
        )
        current_days = self.config_entry.options.get(
            CONF_BACKFILL_DAYS, DEFAULT_BACKFILL_DAYS
        )
        if user_input is not None:
            backfill_changed = user_input[CONF_BACKFILL_MODE] != current_mode or (
                user_input[CONF_BACKFILL_MODE] == BACKFILL_RECENT
                and user_input[CONF_BACKFILL_DAYS] != current_days
            )
            if backfill_changed:
                self.hass.config_entries.async_update_entry(
                    self.config_entry,
                    data={
                        key: value
                        for key, value in self.config_entry.data.items()
                        if key
                        not in (
                            CONF_BACKFILL_ATTEMPTED,
                            CONF_BACKFILL_COMPLETED,
                        )
                    },
                )
            return self.async_create_entry(data=user_input)
        current_scan = self.config_entry.options.get(
            CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL_MINUTES
        )
        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_SCAN_INTERVAL, default=current_scan): vol.All(
                        vol.Coerce(int),
                        vol.Range(
                            min=MIN_SCAN_INTERVAL_MINUTES,
                            max=MAX_SCAN_INTERVAL_MINUTES,
                        ),
                    ),
                    vol.Required(CONF_BACKFILL_MODE, default=current_mode): vol.In(
                        {
                            BACKFILL_DISABLED: "Disabled",
                            BACKFILL_RECENT: "Recent days",
                            BACKFILL_ALL: "All available history",
                        }
                    ),
                    vol.Required(CONF_BACKFILL_DAYS, default=current_days): vol.All(
                        vol.Coerce(int), vol.Range(min=1, max=MAX_BACKFILL_DAYS)
                    ),
                }
            ),
        )
