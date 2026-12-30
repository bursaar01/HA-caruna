"""Tests for backfill, DST analysis, data quality, and statistics import."""

from datetime import date, datetime, timedelta, timezone
from unittest.mock import AsyncMock, Mock, patch

import pytest

from homeassistant.components.recorder.models.statistics import StatisticMeanType
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.caruna_plus.api import CarunaPlusAuthError, EnergyInterval
from custom_components.caruna_plus.const import (
    CONF_ASSET_ID,
    CONF_CUSTOMER_ID,
    CONF_GSRN,
    DOMAIN,
    SERVICE_BACKFILL,
)
from custom_components.caruna_plus.history import (
    analyze_day,
    async_backfill_entry,
    async_import_day,
    expected_intervals_for_day,
    interval_instant,
)

GSRN = "10000000000000000001"
EET = timezone(timedelta(hours=2))

ENTRY_DATA = {
    CONF_USERNAME: "test-user",
    CONF_PASSWORD: "test-password",
    CONF_CUSTOMER_ID: "test-customer",
    CONF_ASSET_ID: "test-asset",
    CONF_GSRN: GSRN,
}


def _row(iso: str, value, status: int | None = 150) -> EnergyInterval:
    """Build an interval row from an ISO timestamp with offset."""
    return EnergyInterval(
        timestamp=datetime.fromisoformat(iso),
        total_consumption=value,
        invoiced_consumption=value,
        total_status=status,
        invoiced_status=status,
    )


def _entry() -> MockConfigEntry:
    """Return a mock config entry for history tests."""
    return MockConfigEntry(domain=DOMAIN, unique_id=GSRN, data=dict(ENTRY_DATA))


def test_expected_intervals_cover_dst_transitions() -> None:
    """Helsinki days have 23, 24, or 25 intervals across DST transitions."""
    assert expected_intervals_for_day(date(2026, 12, 29)) == 24
    assert expected_intervals_for_day(date(2026, 3, 29)) == 23
    assert expected_intervals_for_day(date(2026, 10, 25)) == 25


def test_interval_instant_normalizes_to_utc() -> None:
    """Interval identity is the UTC instant, independent of offset."""
    row = _row("2026-12-29T00:00:00+02:00", 1.0)
    assert interval_instant(row) == datetime(
        2026, 12, 28, 22, 0, tzinfo=timezone.utc
    )


def test_analyze_day_detects_duplicate_instants() -> None:
    """Same UTC instant with different offsets is flagged and deduplicated."""
    first = _row("2026-10-25T03:00:00+03:00", 1.0)
    second = _row("2026-10-25T02:00:00+02:00", 2.0)
    assert interval_instant(first) == interval_instant(second)

    analysis = analyze_day(date(2026, 10, 25), (first, second))

    assert analysis.expected_intervals == 25
    assert len(analysis.rows) == 2
    assert len(analysis.duplicate_instants) == 1
    conflict = analysis.duplicate_instants[0]
    assert conflict.instant == datetime(2026, 10, 25, 0, 0, tzinfo=timezone.utc)
    assert conflict.kept is first
    assert conflict.dropped is second
    assert analysis.unique_rows == (first,)


def test_analyze_day_prefers_measured_row_on_conflict() -> None:
    """A null row loses a conflict against a measured row at one instant."""
    null_row = _row("2026-10-25T03:00:00+03:00", None)
    measured = _row("2026-10-25T02:00:00+02:00", 2.0)

    analysis = analyze_day(date(2026, 10, 25), (null_row, measured))

    assert len(analysis.duplicate_instants) == 1
    assert analysis.unique_rows == (measured,)
    assert analysis.null_consumption_count == 1


def test_analyze_day_counts_quality_signals() -> None:
    """Nulls, negatives, and raw statuses are counted, never rewritten."""
    rows = (
        _row("2026-12-29T00:00:00+02:00", 1.0, status=150),
        _row("2026-12-29T01:00:00+02:00", None, status=150),
        _row("2026-12-29T02:00:00+02:00", -0.5, status=100),
    )

    analysis = analyze_day(date(2026, 12, 29), rows)

    assert analysis.expected_intervals == 24
    assert analysis.null_consumption_count == 1
    assert analysis.negative_consumption_count == 1
    assert analysis.status_counts == {150: 2, 100: 1}
    assert analysis.rows[1].total_consumption is None
    assert analysis.rows[2].total_consumption == -0.5


async def test_import_day_metadata_and_rows(hass: HomeAssistant) -> None:
    """Import sends dashboard-ready metadata and cumulative rows."""
    rows = (
        _row("2026-12-29T00:00:00+02:00", 1.0),
        _row("2026-12-29T01:00:00+02:00", None),
        _row("2026-12-29T02:00:00+02:00", -0.5),
        _row("2026-12-29T03:00:00+02:00", 0.5),
    )
    analysis = analyze_day(date(2026, 12, 29), rows)

    with patch(
        "custom_components.caruna_plus.history.async_add_external_statistics"
    ) as mock_import:
        result = await async_import_day(hass, gsrn=GSRN, analysis=analysis)

    assert result.imported == 2
    assert result.cumulative == 1.5
    metadata = mock_import.call_args[0][1]
    statistics = mock_import.call_args[0][2]
    assert metadata["statistic_id"] == f"caruna_plus:metering_{GSRN}_energy"
    assert metadata["source"] == DOMAIN
    assert metadata["unit_of_measurement"] == "kWh"
    assert metadata["unit_class"] == "energy"
    assert metadata["mean_type"] == StatisticMeanType.ARITHMETIC
    assert metadata["has_sum"] is True
    assert [s["start"] for s in statistics] == [
        datetime(2026, 12, 28, 22, 0, tzinfo=timezone.utc),
        datetime(2026, 12, 29, 1, 0, tzinfo=timezone.utc),
    ]
    assert [s["state"] for s in statistics] == [1.0, 0.5]
    assert [s["sum"] for s in statistics] == [1.0, 1.5]


async def test_backfill_accumulates_and_repeats_identically(
    hass: HomeAssistant, freezer
) -> None:
    """A backfill run is chronological, cumulative, and repeatable."""
    freezer.move_to(datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc))
    entry = _entry()
    entry.add_to_hass(hass)
    rows_by_day = {
        date(2026, 12, 28): (
            _row("2026-12-28T00:00:00+02:00", 1.0),
            _row("2026-12-28T01:00:00+02:00", 2.0),
        ),
        date(2026, 12, 29): (_row("2026-12-29T00:00:00+02:00", 0.5),),
    }

    async def _daily(asset_id, day):
        return rows_by_day[day]

    client = Mock()
    client.async_get_daily_energy = AsyncMock(side_effect=_daily)
    coordinator = Mock()
    coordinator.client = client

    with patch(
        "custom_components.caruna_plus.history.async_add_external_statistics"
    ) as mock_import:
        first = await async_backfill_entry(
            hass, entry, coordinator, date(2026, 12, 28), date(2026, 12, 29)
        )
        first_payloads = [c[0][2] for c in mock_import.call_args_list]
        second = await async_backfill_entry(
            hass, entry, coordinator, date(2026, 12, 28), date(2026, 12, 29)
        )
        second_payloads = [c[0][2] for c in mock_import.call_args_list[2:]]

    assert first.days == 2
    assert first.imported == 3
    assert first == second
    assert first_payloads == second_payloads
    day_one, day_two = first_payloads
    assert [s["sum"] for s in day_one] == [1.0, 3.0]
    assert [s["sum"] for s in day_two] == [3.5]


async def test_backfill_rejects_invalid_ranges(hass: HomeAssistant) -> None:
    """Oversized and reversed ranges are rejected before any request."""
    entry = _entry()
    entry.add_to_hass(hass)
    coordinator = Mock()
    coordinator.client = Mock()

    with pytest.raises(HomeAssistantError):
        await async_backfill_entry(
            hass, entry, coordinator, date(2026, 1, 1), date(2026, 12, 31)
        )
    with pytest.raises(HomeAssistantError):
        await async_backfill_entry(
            hass, entry, coordinator, date(2026, 12, 29), date(2026, 12, 28)
        )
    coordinator.client.async_get_daily_energy.assert_not_called()


async def test_backfill_auth_error_is_sanitized(hass: HomeAssistant) -> None:
    """Auth failures surface without leaking identifiers."""
    entry = _entry()
    entry.add_to_hass(hass)
    client = Mock()
    client.async_get_daily_energy = AsyncMock(
        side_effect=CarunaPlusAuthError("rejected")
    )
    coordinator = Mock()
    coordinator.client = client

    with pytest.raises(HomeAssistantError) as err:
        await async_backfill_entry(
            hass, entry, coordinator, date(2026, 12, 29), date(2026, 12, 29)
        )

    message = str(err.value)
    assert GSRN not in message
    assert "test-asset" not in message


async def test_backfill_service_registered_and_runs(
    hass: HomeAssistant, mock_client_class, freezer
) -> None:
    """The service is registered and imports the requested range."""
    freezer.move_to(datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc))
    entry = _entry()
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert hass.services.has_service(DOMAIN, SERVICE_BACKFILL)

    with patch(
        "custom_components.caruna_plus.history.async_add_external_statistics"
    ) as mock_import:
        await hass.services.async_call(
            DOMAIN,
            SERVICE_BACKFILL,
            {"start_date": "2026-12-28", "end_date": "2026-12-29"},
            blocking=True,
        )
        await hass.async_block_till_done()

    assert mock_import.call_count == 2
