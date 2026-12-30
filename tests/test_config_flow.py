"""Tests for the Caruna+ config flow."""

import logging
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, patch

import pytest
import voluptuous as vol
from homeassistant import config_entries
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_PASSWORD, CONF_SCAN_INTERVAL, CONF_USERNAME
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.caruna_plus.api import (
    Account,
    CarunaPlusAuthError,
    CarunaPlusConnectionError,
    CarunaPlusError,
    MeteringPoint,
)
from custom_components.caruna_plus.config_flow import CREDENTIALS_SCHEMA
from custom_components.caruna_plus.const import (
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
    DOMAIN,
)

CLIENT_PATH = "custom_components.caruna_plus.config_flow.CarunaPlusClient"

USER_INPUT = {
    CONF_USERNAME: "test-user",
    CONF_PASSWORD: "test-password",
}

GSRN_ONE = "10000000000000000001"
GSRN_TWO = "10000000000000000002"

SINGLE_ACCOUNT = Account(
    customer_id="test-customer",
    metering_points=(
        MeteringPoint(
            gsrn=GSRN_ONE, asset_id="test-asset", customer_id="test-customer"
        ),
    ),
)

MULTI_ACCOUNT = Account(
    customer_id="test-customer",
    metering_points=(
        MeteringPoint(
            gsrn=GSRN_ONE, asset_id="test-asset-1", customer_id="test-customer"
        ),
        MeteringPoint(
            gsrn=GSRN_TWO, asset_id="test-asset-2", customer_id="test-customer"
        ),
    ),
)

ENTRY_DATA = {
    CONF_USERNAME: "test-user",
    CONF_PASSWORD: "test-password",
    CONF_CUSTOMER_ID: "test-customer",
    CONF_ASSET_ID: "test-asset",
    CONF_GSRN: GSRN_ONE,
}

ENTRY_OPTIONS = {
    CONF_BACKFILL_MODE: BACKFILL_DISABLED,
    CONF_BACKFILL_DAYS: DEFAULT_BACKFILL_DAYS,
}


def _mock_client(mock_class, *, account=None, side_effect=None) -> None:
    """Configure the patched client class for a test."""
    mock_class.return_value.async_validate_account = AsyncMock(
        return_value=account, side_effect=side_effect
    )
    mock_class.return_value.async_close = AsyncMock()


def _entry_data(**overrides):
    """Return entry data with optional overrides."""
    return {**ENTRY_DATA, **overrides}


async def _start_user_flow(hass: HomeAssistant):
    """Start the user flow and return the first form result."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    return result


@pytest.mark.parametrize("days", [1, 62])
def test_backfill_days_schema_accepts_boundaries(days) -> None:
    """Recent backfill accepts the minimum and maximum day counts."""
    validated = CREDENTIALS_SCHEMA(
        {
            **USER_INPUT,
            CONF_BACKFILL_MODE: BACKFILL_RECENT,
            CONF_BACKFILL_DAYS: days,
        }
    )

    assert validated[CONF_BACKFILL_DAYS] == days


@pytest.mark.parametrize("days", [-1, 0, 63])
def test_backfill_days_schema_rejects_invalid_values(days) -> None:
    """Recent backfill rejects values outside the supported range."""
    with pytest.raises(vol.Invalid):
        CREDENTIALS_SCHEMA(
            {
                **USER_INPUT,
                CONF_BACKFILL_MODE: BACKFILL_RECENT,
                CONF_BACKFILL_DAYS: days,
            }
        )


async def test_user_flow_single_metering_point(
    hass: HomeAssistant, mock_client_class
) -> None:
    """Valid credentials with one metering point create an entry directly."""
    with patch(CLIENT_PATH) as mock_class:
        _mock_client(mock_class, account=SINGLE_ACCOUNT)
        result = await _start_user_flow(hass)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], USER_INPUT
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Caruna+"
    assert result["data"] == _entry_data()
    assert result["options"] == ENTRY_OPTIONS
    entry = result["result"]
    assert entry.unique_id == GSRN_ONE
    assert entry.state is ConfigEntryState.LOADED


@pytest.mark.parametrize(
    "mode,days",
    [(BACKFILL_RECENT, 14), (BACKFILL_ALL, DEFAULT_BACKFILL_DAYS)],
)
async def test_user_flow_stores_automatic_backfill_mode(
    hass: HomeAssistant, mode, days
) -> None:
    """The selected automatic backfill mode and range are stored."""
    with (
        patch(CLIENT_PATH) as mock_class,
        patch("custom_components.caruna_plus.async_setup_entry", return_value=True),
    ):
        _mock_client(mock_class, account=SINGLE_ACCOUNT)
        result = await _start_user_flow(hass)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                **USER_INPUT,
                CONF_BACKFILL_MODE: mode,
                CONF_BACKFILL_DAYS: days,
            },
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["options"][CONF_BACKFILL_MODE] == mode
    assert result["options"][CONF_BACKFILL_DAYS] == days


async def test_user_flow_invalid_auth(hass: HomeAssistant) -> None:
    """Rejected credentials show the invalid_auth error."""
    with patch(CLIENT_PATH) as mock_class:
        _mock_client(mock_class, side_effect=CarunaPlusAuthError("rejected"))
        result = await _start_user_flow(hass)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], USER_INPUT
        )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {"base": "invalid_auth"}


async def test_user_flow_cannot_connect(hass: HomeAssistant) -> None:
    """A connection failure shows the cannot_connect error."""
    with patch(CLIENT_PATH) as mock_class:
        _mock_client(mock_class, side_effect=CarunaPlusConnectionError("offline"))
        result = await _start_user_flow(hass)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], USER_INPUT
        )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "cannot_connect"}


async def test_user_flow_unknown_error(hass: HomeAssistant, caplog) -> None:
    """An unexpected client error shows and logs the unknown error."""
    caplog.set_level(
        logging.WARNING, logger="custom_components.caruna_plus.config_flow"
    )
    with patch(CLIENT_PATH) as mock_class:
        _mock_client(mock_class, side_effect=CarunaPlusError("boom"))
        result = await _start_user_flow(hass)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], USER_INPUT
        )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "unknown"}
    assert "Caruna+ account validation failed: boom" in caplog.text


async def test_user_flow_no_metering_points(hass: HomeAssistant) -> None:
    """An account without metering points shows a dedicated error."""
    empty_account = Account(customer_id="test-customer", metering_points=())
    with patch(CLIENT_PATH) as mock_class:
        _mock_client(mock_class, account=empty_account)
        result = await _start_user_flow(hass)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], USER_INPUT
        )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "no_metering_points"}


async def test_user_flow_multiple_metering_points(
    hass: HomeAssistant, mock_client_class
) -> None:
    """Several metering points lead to a selection step before creation."""
    with patch(CLIENT_PATH) as mock_class:
        _mock_client(mock_class, account=MULTI_ACCOUNT)
        result = await _start_user_flow(hass)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], USER_INPUT
        )

        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == "metering_point"

        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_GSRN: GSRN_TWO}
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Caruna+ (****0002)"
    assert result["data"] == _entry_data(
        **{CONF_ASSET_ID: "test-asset-2", CONF_GSRN: GSRN_TWO}
    )
    entry = result["result"]
    assert entry.unique_id == GSRN_TWO


async def test_user_flow_already_configured(hass: HomeAssistant) -> None:
    """A metering point that is already configured aborts the flow."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=GSRN_ONE,
        data=_entry_data(),
    )
    entry.add_to_hass(hass)

    with patch(CLIENT_PATH) as mock_class:
        _mock_client(mock_class, account=SINGLE_ACCOUNT)
        result = await _start_user_flow(hass)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], USER_INPUT
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_reauth_flow(hass: HomeAssistant, mock_client_class) -> None:
    """Reauth validates new credentials and updates the existing entry."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=GSRN_ONE,
        data=_entry_data(
            **{
                CONF_PASSWORD: "old-password",
                CONF_BACKFILL_ATTEMPTED: "2026-12-29",
                CONF_BACKFILL_COMPLETED: "2026-12-29",
            }
        ),
        options={
            CONF_BACKFILL_MODE: BACKFILL_ALL,
            CONF_BACKFILL_DAYS: DEFAULT_BACKFILL_DAYS,
        },
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    with patch(CLIENT_PATH) as mock_class:
        _mock_client(mock_class, account=SINGLE_ACCOUNT)
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={
                "source": config_entries.SOURCE_REAUTH,
                "entry_id": entry.entry_id,
                "unique_id": entry.unique_id,
            },
            data=entry.data,
        )
        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == "reauth_confirm"

        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_USERNAME: "test-user", CONF_PASSWORD: "new-password"},
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert entry.data[CONF_PASSWORD] == "new-password"
    assert entry.data[CONF_BACKFILL_ATTEMPTED] == "2026-12-29"
    assert entry.data[CONF_BACKFILL_COMPLETED] == "2026-12-29"
    assert entry.options[CONF_BACKFILL_MODE] == BACKFILL_ALL
    assert entry.state is ConfigEntryState.LOADED


async def test_reauth_flow_invalid_auth(hass: HomeAssistant) -> None:
    """Rejected reauth credentials keep the entry unchanged."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=GSRN_ONE,
        data=_entry_data(**{CONF_PASSWORD: "old-password"}),
    )
    entry.add_to_hass(hass)

    with patch(CLIENT_PATH) as mock_class:
        _mock_client(mock_class, side_effect=CarunaPlusAuthError("rejected"))
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={
                "source": config_entries.SOURCE_REAUTH,
                "entry_id": entry.entry_id,
                "unique_id": entry.unique_id,
            },
            data=entry.data,
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_USERNAME: "test-user", CONF_PASSWORD: "wrong-password"},
        )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reauth_confirm"
    assert result["errors"] == {"base": "invalid_auth"}
    assert entry.data[CONF_PASSWORD] == "old-password"


async def test_options_flow_updates_scan_interval(
    hass: HomeAssistant, mock_client_class, freezer
) -> None:
    """Options flow updates the polling interval and reloads the entry."""
    freezer.move_to(datetime(2026, 12, 30, 12, 0, tzinfo=UTC))
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=GSRN_ONE,
        data=_entry_data(
            **{
                CONF_BACKFILL_ATTEMPTED: "2026-12-29",
                CONF_BACKFILL_COMPLETED: "2026-12-29",
            }
        ),
        options={CONF_SCAN_INTERVAL: 30},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "init"

    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_SCAN_INTERVAL: 60}
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options[CONF_SCAN_INTERVAL] == 60
    assert entry.options[CONF_BACKFILL_MODE] == BACKFILL_DISABLED
    assert entry.data[CONF_BACKFILL_ATTEMPTED] == "2026-12-29"
    assert entry.data[CONF_BACKFILL_COMPLETED] == "2026-12-29"
    assert entry.state is ConfigEntryState.LOADED
    assert entry.runtime_data.update_interval == timedelta(minutes=60)


async def test_options_flow_backfill_change_clears_completion(
    hass: HomeAssistant, mock_client_class, freezer
) -> None:
    """Changing backfill settings clears completion and schedules a new run."""
    freezer.move_to(datetime(2026, 12, 30, 12, 0, tzinfo=UTC))
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=GSRN_ONE,
        data=_entry_data(
            **{
                CONF_BACKFILL_ATTEMPTED: "2026-12-29",
                CONF_BACKFILL_COMPLETED: "2026-12-29",
            }
        ),
        options={
            CONF_SCAN_INTERVAL: 30,
            CONF_BACKFILL_MODE: BACKFILL_DISABLED,
            CONF_BACKFILL_DAYS: DEFAULT_BACKFILL_DAYS,
        },
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    with patch.object(entry, "async_create_background_task") as mock_task:
        result = await hass.config_entries.options.async_init(entry.entry_id)
        result = await hass.config_entries.options.async_configure(
            result["flow_id"],
            {
                CONF_SCAN_INTERVAL: 30,
                CONF_BACKFILL_MODE: BACKFILL_ALL,
                CONF_BACKFILL_DAYS: DEFAULT_BACKFILL_DAYS,
            },
        )
        await hass.async_block_till_done()
        mock_task.assert_called_once()
        mock_task.call_args.args[1].close()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert CONF_BACKFILL_ATTEMPTED not in entry.data
    assert CONF_BACKFILL_COMPLETED not in entry.data
    assert entry.options[CONF_BACKFILL_MODE] == BACKFILL_ALL
    assert entry.state is ConfigEntryState.LOADED


async def test_options_flow_irrelevant_days_change_preserves_completion(
    hass: HomeAssistant, mock_client_class, freezer
) -> None:
    """Editing unused day count in all-history mode does not restart import."""
    freezer.move_to(datetime(2026, 12, 30, 12, 0, tzinfo=UTC))
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=GSRN_ONE,
        data=_entry_data(
            **{
                CONF_BACKFILL_ATTEMPTED: "2026-12-29",
                CONF_BACKFILL_COMPLETED: "2026-12-29",
            }
        ),
        options={
            CONF_SCAN_INTERVAL: 30,
            CONF_BACKFILL_MODE: BACKFILL_ALL,
            CONF_BACKFILL_DAYS: DEFAULT_BACKFILL_DAYS,
        },
    )
    entry.add_to_hass(hass)

    with patch.object(entry, "async_create_background_task") as mock_task:
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        result = await hass.config_entries.options.async_init(entry.entry_id)
        result = await hass.config_entries.options.async_configure(
            result["flow_id"],
            {
                CONF_SCAN_INTERVAL: 30,
                CONF_BACKFILL_MODE: BACKFILL_ALL,
                CONF_BACKFILL_DAYS: 14,
            },
        )
        await hass.async_block_till_done()

    mock_task.assert_not_called()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.data[CONF_BACKFILL_ATTEMPTED] == "2026-12-29"
    assert entry.data[CONF_BACKFILL_COMPLETED] == "2026-12-29"
    assert entry.options[CONF_BACKFILL_DAYS] == 14
    assert entry.state is ConfigEntryState.LOADED
