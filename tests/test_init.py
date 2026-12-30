"""Tests for Caruna+ config entry setup."""

from datetime import UTC, datetime
from unittest.mock import patch

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import HomeAssistant
from homeassistant.loader import async_get_integration
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.caruna_plus.const import (
    BACKFILL_ALL,
    BACKFILL_RECENT,
    CONF_ASSET_ID,
    CONF_BACKFILL_ATTEMPTED,
    CONF_BACKFILL_COMPLETED,
    CONF_BACKFILL_DAYS,
    CONF_BACKFILL_MODE,
    CONF_CUSTOMER_ID,
    CONF_GSRN,
    DOMAIN,
)

GSRN_ONE = "10000000000000000001"

ENTRY_DATA = {
    CONF_USERNAME: "test-user",
    CONF_PASSWORD: "test-password",
    CONF_CUSTOMER_ID: "test-customer",
    CONF_ASSET_ID: "test-asset",
    CONF_GSRN: GSRN_ONE,
}


def _mock_entry(**overrides) -> MockConfigEntry:
    """Return a mock config entry with fake, non-secret values."""
    options = overrides.pop("options", {})
    return MockConfigEntry(
        domain=DOMAIN,
        unique_id=GSRN_ONE,
        data={**ENTRY_DATA, **overrides},
        options=options,
    )


async def test_integration_loads(hass: HomeAssistant) -> None:
    """Home Assistant resolves the integration and reads its manifest."""
    integration = await async_get_integration(hass, DOMAIN)

    assert integration.manifest["domain"] == DOMAIN
    assert integration.manifest["name"] == "Caruna+"
    assert integration.manifest["config_flow"] is True
    assert integration.manifest["version"] == "0.5.0"


async def test_setup_and_unload_entry(hass: HomeAssistant, mock_client_class) -> None:
    """A config entry sets up and unloads cleanly."""
    entry = _mock_entry()
    entry.add_to_hass(hass)

    with patch.object(entry, "async_create_background_task") as mock_task:
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    mock_task.assert_not_called()
    assert entry.state is ConfigEntryState.LOADED

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.NOT_LOADED
    mock_client_class.return_value.async_close.assert_awaited()


@pytest.mark.parametrize("mode", [BACKFILL_RECENT, BACKFILL_ALL])
async def test_setup_schedules_automatic_backfill(
    hass: HomeAssistant, mock_client_class, mode, freezer
) -> None:
    """An opted-in entry schedules a new end date after an earlier attempt."""
    freezer.move_to(datetime(2026, 12, 30, 12, 0, tzinfo=UTC))
    entry = _mock_entry(
        options={CONF_BACKFILL_MODE: mode, CONF_BACKFILL_DAYS: 2},
        **{CONF_BACKFILL_ATTEMPTED: "2026-12-28"},
    )
    entry.add_to_hass(hass)

    with patch.object(entry, "async_create_background_task") as mock_task:
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        mock_task.assert_called_once()
        assert mock_task.call_args.args[2] == "caruna_plus automatic backfill"
        mock_task.call_args.args[1].close()


async def test_setup_skips_completed_automatic_backfill(
    hass: HomeAssistant, mock_client_class
) -> None:
    """A completed automatic backfill is not scheduled again on restart."""
    entry = _mock_entry(
        options={CONF_BACKFILL_MODE: BACKFILL_ALL, CONF_BACKFILL_DAYS: 2},
        **{CONF_BACKFILL_COMPLETED: "2026-12-29"},
    )
    entry.add_to_hass(hass)

    with patch.object(entry, "async_create_background_task") as mock_task:
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    mock_task.assert_not_called()


async def test_setup_skips_same_day_attempted_backfill(
    hass: HomeAssistant, mock_client_class, freezer
) -> None:
    """A failed attempt is not repeated on every same-day restart."""
    freezer.move_to(datetime(2026, 12, 30, 12, 0, tzinfo=UTC))
    entry = _mock_entry(
        options={CONF_BACKFILL_MODE: BACKFILL_RECENT, CONF_BACKFILL_DAYS: 2},
        **{CONF_BACKFILL_ATTEMPTED: "2026-12-29"},
    )
    entry.add_to_hass(hass)

    with patch.object(entry, "async_create_background_task") as mock_task:
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    mock_task.assert_not_called()
