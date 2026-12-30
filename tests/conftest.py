"""Shared fixtures for the Caruna+ tests."""

from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch

import pytest

from custom_components.caruna_plus.api import EnergyInterval

EET = timezone(timedelta(hours=2))

DEFAULT_HOURLY = (
    EnergyInterval(
        timestamp=datetime(2026, 12, 29, 22, 0, tzinfo=EET),
        total_consumption=0.32,
        invoiced_consumption=0.32,
        total_status=150,
        invoiced_status=150,
    ),
    EnergyInterval(
        timestamp=datetime(2026, 12, 29, 23, 0, tzinfo=EET),
        total_consumption=0.27,
        invoiced_consumption=0.27,
        total_status=150,
        invoiced_status=150,
    ),
)

DEFAULT_MONTHLY = (
    EnergyInterval(
        timestamp=datetime(2026, 12, 28, 0, 0, tzinfo=EET),
        total_consumption=10.0,
        invoiced_consumption=10.0,
        total_status=150,
        invoiced_status=150,
    ),
    EnergyInterval(
        timestamp=datetime(2026, 12, 29, 0, 0, tzinfo=EET),
        total_consumption=8.5,
        invoiced_consumption=8.5,
        total_status=150,
        invoiced_status=150,
    ),
    # Placeholder row without a measurement; must not be selected.
    EnergyInterval(
        timestamp=datetime(2026, 12, 30, 0, 0, tzinfo=EET),
        total_consumption=None,
        invoiced_consumption=None,
        total_status=None,
        invoiced_status=None,
    ),
)


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    """Enable the custom_components directory for every test."""
    yield


@pytest.fixture
def mock_client_class():
    """Patch the setup client class with canned consumption data."""
    with patch("custom_components.caruna_plus.CarunaPlusClient") as mock_class:
        client = mock_class.return_value
        client.async_get_monthly_energy = AsyncMock(return_value=DEFAULT_MONTHLY)
        client.async_get_daily_energy = AsyncMock(return_value=DEFAULT_HOURLY)
        client.async_close = AsyncMock()
        yield mock_class
