"""Tests for the Caruna+ data update coordinator."""

from datetime import date, datetime, timedelta, timezone
from unittest.mock import AsyncMock, Mock, call

import pytest

from homeassistant.const import CONF_PASSWORD, CONF_SCAN_INTERVAL, CONF_USERNAME
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import UpdateFailed
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.caruna_plus.api import (
    CarunaPlusAuthError,
    CarunaPlusConnectionError,
    EnergyInterval,
)
from custom_components.caruna_plus.const import (
    CONF_ASSET_ID,
    CONF_CUSTOMER_ID,
    CONF_GSRN,
    DEFAULT_SCAN_INTERVAL_MINUTES,
    DOMAIN,
    RETRY_SCAN_INTERVAL_MINUTES,
)
from custom_components.caruna_plus.coordinator import CarunaPlusCoordinator
from tests.conftest import DEFAULT_HOURLY, DEFAULT_MONTHLY, EET

GSRN = "10000000000000000001"

STALE_MONTHLY = (
    EnergyInterval(
        timestamp=datetime(2026, 12, 27, 0, 0, tzinfo=EET),
        total_consumption=5.0,
        invoiced_consumption=5.0,
        total_status=150,
        invoiced_status=150,
    ),
)


def _make_entry(options=None) -> MockConfigEntry:
    """Return a mock config entry for coordinator tests."""
    return MockConfigEntry(
        domain=DOMAIN,
        unique_id=GSRN,
        data={
            CONF_USERNAME: "test-user",
            CONF_PASSWORD: "test-password",
            CONF_CUSTOMER_ID: "test-customer",
            CONF_ASSET_ID: "test-asset",
            CONF_GSRN: GSRN,
        },
        options=options or {},
    )


def _make_coordinator(hass, client, entry=None) -> CarunaPlusCoordinator:
    """Build a coordinator with a mock client."""
    entry = entry or _make_entry()
    entry.add_to_hass(hass)
    return CarunaPlusCoordinator(hass, entry, client)


def _mock_client(monthly=DEFAULT_MONTHLY, hourly=DEFAULT_HOURLY) -> Mock:
    """Return a mock client returning canned data."""
    client = Mock()
    client.async_get_monthly_energy = AsyncMock(return_value=monthly)
    client.async_get_daily_energy = AsyncMock(return_value=hourly)
    return client


async def test_update_builds_latest_data(hass, freezer) -> None:
    """Refresh selects the latest measured day and fetches hourly rows."""
    freezer.move_to(datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc))
    client = _mock_client()
    coordinator = _make_coordinator(hass, client)

    data = await coordinator._async_update_data()

    assert data.day == date(2026, 12, 29)
    assert data.daily_total == 8.5
    assert data.daily_status == 150
    assert data.hourly == DEFAULT_HOURLY
    assert data.latest_interval is DEFAULT_HOURLY[-1]
    client.async_get_monthly_energy.assert_awaited_once_with(
        "test-asset", 2026, 12
    )
    client.async_get_daily_energy.assert_awaited_once_with(
        "test-asset", date(2026, 12, 29)
    )


async def test_update_falls_back_to_previous_month(hass, freezer) -> None:
    """An empty current month falls back to the previous month."""
    freezer.move_to(datetime(2027, 1, 15, 12, 0, tzinfo=timezone.utc))
    client = Mock()
    client.async_get_monthly_energy = AsyncMock(
        side_effect=[(), DEFAULT_MONTHLY]
    )
    client.async_get_daily_energy = AsyncMock(return_value=DEFAULT_HOURLY)
    coordinator = _make_coordinator(hass, client)

    data = await coordinator._async_update_data()

    assert data.day == date(2026, 12, 29)
    assert client.async_get_monthly_energy.await_count == 2
    assert client.async_get_monthly_energy.await_args_list[1] == call(
        "test-asset", 2026, 12
    )


async def test_update_without_any_data(hass, freezer) -> None:
    """No measured rows in any month yields empty data without hourly."""
    freezer.move_to(datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc))
    client = _mock_client(monthly=(), hourly=())
    coordinator = _make_coordinator(hass, client)

    data = await coordinator._async_update_data()

    assert data.day is None
    assert data.hourly == ()
    assert data.daily_total is None
    assert data.latest_interval is None
    assert client.async_get_monthly_energy.await_count == 2
    assert client.async_get_daily_energy.await_count == 0


async def test_auth_error_raises_config_entry_auth_failed(hass, freezer) -> None:
    """Persistent auth rejection maps to ConfigEntryAuthFailed."""
    freezer.move_to(datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc))
    client = _mock_client()
    client.async_get_monthly_energy = AsyncMock(
        side_effect=CarunaPlusAuthError("rejected")
    )
    coordinator = _make_coordinator(hass, client)

    with pytest.raises(ConfigEntryAuthFailed):
        await coordinator._async_update_data()


async def test_connection_error_raises_update_failed(hass, freezer) -> None:
    """Connection failures map to UpdateFailed for availability."""
    freezer.move_to(datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc))
    client = _mock_client()
    client.async_get_monthly_energy = AsyncMock(
        side_effect=CarunaPlusConnectionError("offline")
    )
    coordinator = _make_coordinator(hass, client)

    with pytest.raises(UpdateFailed):
        await coordinator._async_update_data()


async def test_targeted_retry_after_update_window(hass, freezer) -> None:
    """Stale data after the daily window shortens the interval."""
    freezer.move_to(datetime(2026, 12, 30, 14, 0, tzinfo=timezone.utc))
    client = _mock_client(monthly=STALE_MONTHLY)
    coordinator = _make_coordinator(hass, client)

    await coordinator._async_update_data()

    assert coordinator.update_interval == timedelta(
        minutes=RETRY_SCAN_INTERVAL_MINUTES
    )


async def test_normal_interval_before_update_window(hass, freezer) -> None:
    """Stale data before the window keeps the configured interval."""
    freezer.move_to(datetime(2026, 12, 30, 8, 0, tzinfo=timezone.utc))
    client = _mock_client(monthly=STALE_MONTHLY)
    coordinator = _make_coordinator(hass, client)

    await coordinator._async_update_data()

    assert coordinator.update_interval == timedelta(
        minutes=DEFAULT_SCAN_INTERVAL_MINUTES
    )


async def test_fresh_data_keeps_configured_interval(hass, freezer) -> None:
    """Fresh data keeps the configured interval even after the window."""
    freezer.move_to(datetime(2026, 12, 30, 14, 0, tzinfo=timezone.utc))
    client = _mock_client()
    coordinator = _make_coordinator(hass, client)

    await coordinator._async_update_data()

    assert coordinator.update_interval == timedelta(
        minutes=DEFAULT_SCAN_INTERVAL_MINUTES
    )


async def test_scan_interval_from_options(hass) -> None:
    """The configured options scan interval is used at construction."""
    entry = _make_entry(options={CONF_SCAN_INTERVAL: 60})
    coordinator = _make_coordinator(hass, _mock_client(), entry=entry)

    assert coordinator.update_interval == timedelta(minutes=60)
