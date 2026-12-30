"""Tests for backfill, DST analysis, data quality, and statistics import."""

import logging
from datetime import UTC, date, datetime, timedelta, timezone
from unittest.mock import AsyncMock, Mock, patch

import pytest
from homeassistant.components.recorder.models.statistics import StatisticMeanType
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.caruna_plus.api import CarunaPlusAuthError, EnergyInterval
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
    SERVICE_BACKFILL,
)
from custom_components.caruna_plus.history import (
    BackfillResult,
    analyze_day,
    async_automatic_backfill,
    async_backfill_chunked,
    async_backfill_entry,
    async_find_oldest_energy_date,
    async_import_day,
    async_validate_backfill_end,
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


def _entry(**overrides) -> MockConfigEntry:
    """Return a mock config entry for history tests."""
    options = overrides.pop("options", {})
    return MockConfigEntry(
        domain=DOMAIN,
        unique_id=GSRN,
        data={**ENTRY_DATA, **overrides},
        options=options,
    )


def test_expected_intervals_cover_dst_transitions() -> None:
    """Helsinki days have 23, 24, or 25 intervals across DST transitions."""
    assert expected_intervals_for_day(date(2026, 12, 29)) == 24
    assert expected_intervals_for_day(date(2026, 3, 29)) == 23
    assert expected_intervals_for_day(date(2026, 10, 25)) == 25


def test_interval_instant_normalizes_to_utc() -> None:
    """Interval identity is the UTC instant, independent of offset."""
    row = _row("2026-12-29T00:00:00+02:00", 1.0)
    assert interval_instant(row) == datetime(2026, 12, 28, 22, 0, tzinfo=UTC)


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
    assert conflict.instant == datetime(2026, 10, 25, 0, 0, tzinfo=UTC)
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
        datetime(2026, 12, 28, 22, 0, tzinfo=UTC),
        datetime(2026, 12, 29, 1, 0, tzinfo=UTC),
    ]
    assert [s["state"] for s in statistics] == [1.0, 0.5]
    assert [s["sum"] for s in statistics] == [1.0, 1.5]


async def test_backfill_uses_sum_baseline(hass: HomeAssistant) -> None:
    """A chunk baseline is included in imported rows and the result."""
    entry = _entry()
    client = Mock()
    client.async_get_daily_energy = AsyncMock(
        return_value=(_row("2026-12-29T00:00:00+02:00", 0.5),)
    )
    coordinator = Mock()
    coordinator.client = client

    with patch(
        "custom_components.caruna_plus.history.async_add_external_statistics"
    ) as mock_import:
        result = await async_backfill_entry(
            hass,
            entry,
            coordinator,
            date(2026, 12, 29),
            date(2026, 12, 29),
            sum_baseline=40.0,
        )

    statistics = mock_import.call_args[0][2]
    assert statistics[0]["sum"] == 40.5
    assert result.cumulative == 40.5


async def test_backfill_accumulates_and_repeats_identically(
    hass: HomeAssistant, freezer
) -> None:
    """A backfill run is chronological, cumulative, and repeatable."""
    freezer.move_to(datetime(2026, 12, 30, 12, 0, tzinfo=UTC))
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


@pytest.mark.parametrize(
    "days,expected_start",
    [(1, date(2026, 12, 29)), (2, date(2026, 12, 28))],
)
async def test_automatic_backfill_marks_completion_and_does_not_repeat(
    hass: HomeAssistant, freezer, days, expected_start
) -> None:
    """A successful automatic run stores its range end and never repeats."""
    freezer.move_to(datetime(2026, 12, 30, 12, 0, tzinfo=UTC))
    entry = _entry(
        options={CONF_BACKFILL_MODE: BACKFILL_RECENT, CONF_BACKFILL_DAYS: days}
    )
    entry.add_to_hass(hass)
    entry.runtime_data = Mock()
    result = BackfillResult(days=days, imported=48, conflicts=0, nulls=0, negatives=0)

    with (
        patch(
            "custom_components.caruna_plus.history.async_validate_backfill_end",
            AsyncMock(),
        ) as mock_validate,
        patch(
            "custom_components.caruna_plus.history.async_backfill_entry",
            AsyncMock(return_value=result),
        ) as mock_backfill,
    ):
        await async_automatic_backfill(hass, entry)
        await async_automatic_backfill(hass, entry)

    mock_validate.assert_awaited_once()
    mock_backfill.assert_awaited_once()
    assert mock_backfill.await_args.args[3] == expected_start
    assert mock_backfill.await_args.args[4] == date(2026, 12, 29)
    assert entry.data[CONF_BACKFILL_ATTEMPTED] == "2026-12-29"
    assert entry.data[CONF_BACKFILL_COMPLETED] == "2026-12-29"


async def test_automatic_backfill_failure_is_logged_without_completion(
    hass: HomeAssistant, freezer, caplog
) -> None:
    """Failure records the attempt and suppresses a same-day retry."""
    freezer.move_to(datetime(2026, 12, 30, 12, 0, tzinfo=UTC))
    caplog.set_level(logging.WARNING, logger="custom_components.caruna_plus.history")
    entry = _entry(options={CONF_BACKFILL_MODE: BACKFILL_RECENT, CONF_BACKFILL_DAYS: 2})
    entry.add_to_hass(hass)
    entry.runtime_data = Mock()

    with (
        patch(
            "custom_components.caruna_plus.history.async_validate_backfill_end",
            AsyncMock(),
        ) as mock_validate,
        patch(
            "custom_components.caruna_plus.history.async_backfill_entry",
            AsyncMock(side_effect=HomeAssistantError("sanitized failure")),
        ) as mock_backfill,
    ):
        await async_automatic_backfill(hass, entry)
        await async_automatic_backfill(hass, entry)

    mock_validate.assert_awaited_once()
    mock_backfill.assert_awaited_once()
    assert entry.data[CONF_BACKFILL_ATTEMPTED] == "2026-12-29"
    assert CONF_BACKFILL_COMPLETED not in entry.data
    assert "Caruna+ automatic backfill failed: sanitized failure" in caplog.text


async def test_automatic_all_history_starts_at_oldest_date(
    hass: HomeAssistant, freezer
) -> None:
    """All-history mode discovers the oldest date before chunked import."""
    freezer.move_to(datetime(2026, 12, 30, 12, 0, tzinfo=UTC))
    entry = _entry(options={CONF_BACKFILL_MODE: BACKFILL_ALL})
    entry.add_to_hass(hass)
    entry.runtime_data = Mock()
    result = BackfillResult(
        days=100, imported=2400, conflicts=0, nulls=0, negatives=0, cumulative=50.0
    )

    with (
        patch(
            "custom_components.caruna_plus.history.async_validate_backfill_end",
            AsyncMock(),
        ),
        patch(
            "custom_components.caruna_plus.history.async_find_oldest_energy_date",
            AsyncMock(return_value=date(2020, 1, 2)),
        ) as mock_find,
        patch(
            "custom_components.caruna_plus.history.async_backfill_chunked",
            AsyncMock(return_value=result),
        ) as mock_chunk,
    ):
        await async_automatic_backfill(hass, entry)

    assert mock_find.await_args.args[1] == "test-asset"
    assert mock_find.await_args.args[2] == date(2026, 12, 29)
    assert mock_chunk.await_args.args[3] == date(2020, 1, 2)
    assert mock_chunk.await_args.args[4] == date(2026, 12, 29)
    assert entry.data[CONF_BACKFILL_ATTEMPTED] == "2026-12-29"
    assert entry.data[CONF_BACKFILL_COMPLETED] == "2026-12-29"


async def test_validate_backfill_end_accepts_complete_day() -> None:
    """A full day of measured intervals passes automatic end validation."""
    rows = tuple(_row(f"2026-12-29T{hour:02d}:00:00+02:00", 1.0) for hour in range(24))
    client = Mock()
    client.async_get_daily_energy = AsyncMock(return_value=rows)

    await async_validate_backfill_end(client, "test-asset", date(2026, 12, 29))

    client.async_get_daily_energy.assert_awaited_once_with(
        "test-asset", date(2026, 12, 29)
    )


@pytest.mark.parametrize(
    "rows",
    [(), (_row("2026-12-29T00:00:00+02:00", None),)],
)
async def test_validate_backfill_end_rejects_incomplete_day(rows) -> None:
    """Empty and null-containing latest days are not marked complete."""
    client = Mock()
    client.async_get_daily_energy = AsyncMock(return_value=rows)

    with pytest.raises(HomeAssistantError, match="incomplete"):
        await async_validate_backfill_end(client, "test-asset", date(2026, 12, 29))


async def test_automatic_backfill_unexpected_error_is_sanitized(
    hass: HomeAssistant, freezer, caplog
) -> None:
    """Unexpected task errors log only the exception type, not its message."""
    freezer.move_to(datetime(2026, 12, 30, 12, 0, tzinfo=UTC))
    caplog.set_level(logging.WARNING, logger="custom_components.caruna_plus.history")
    entry = _entry(options={CONF_BACKFILL_MODE: BACKFILL_RECENT, CONF_BACKFILL_DAYS: 2})
    entry.add_to_hass(hass)
    entry.runtime_data = Mock()

    with patch(
        "custom_components.caruna_plus.history.async_validate_backfill_end",
        AsyncMock(side_effect=ValueError("sensitive detail")),
    ):
        await async_automatic_backfill(hass, entry)

    assert entry.data[CONF_BACKFILL_ATTEMPTED] == "2026-12-29"
    assert CONF_BACKFILL_COMPLETED not in entry.data
    assert "ValueError" in caplog.text
    assert "sensitive detail" not in caplog.text


async def test_automatic_backfill_without_runtime_data_does_nothing(
    hass: HomeAssistant,
) -> None:
    """An entry without a coordinator cannot start an automatic import."""
    entry = _entry(options={CONF_BACKFILL_MODE: BACKFILL_RECENT})
    entry.add_to_hass(hass)

    await async_automatic_backfill(hass, entry)

    assert CONF_BACKFILL_ATTEMPTED not in entry.data
    assert CONF_BACKFILL_COMPLETED not in entry.data


async def test_chunked_backfill_preserves_cumulative_sum(
    hass: HomeAssistant,
) -> None:
    """Chunks cover 63 days and carry the cumulative sum into chunk two."""
    first = BackfillResult(
        days=62, imported=100, conflicts=1, nulls=2, negatives=3, cumulative=100.0
    )
    second = BackfillResult(
        days=1, imported=24, conflicts=4, nulls=5, negatives=6, cumulative=110.0
    )
    with patch(
        "custom_components.caruna_plus.history.async_backfill_entry",
        AsyncMock(side_effect=[first, second]),
    ) as mock_backfill:
        result = await async_backfill_chunked(
            hass,
            _entry(),
            Mock(),
            date(2026, 1, 1),
            date(2026, 3, 4),
        )

    assert mock_backfill.await_count == 2
    first_call, second_call = mock_backfill.await_args_list
    assert first_call.args[3] == date(2026, 1, 1)
    assert first_call.args[4] == date(2026, 3, 3)
    assert first_call.kwargs["sum_baseline"] == 0.0
    assert second_call.args[3] == date(2026, 3, 4)
    assert second_call.args[4] == date(2026, 3, 4)
    assert second_call.kwargs["sum_baseline"] == 100.0
    assert result.days == 63
    assert result.imported == 124
    assert result.conflicts == 5
    assert result.nulls == 7
    assert result.negatives == 9
    assert result.cumulative == 110.0


async def test_oldest_discovery_probes_backward_and_stops_after_empty_months() -> None:
    """Discovery keeps the oldest measured row and stops after empty months."""
    client = Mock()
    client.async_get_monthly_energy = AsyncMock(
        side_effect=[
            (_row("2026-12-10T00:00:00+02:00", 1.0),),
            (),
            (_row("2026-10-05T00:00:00+03:00", 2.0),),
            (),
            (),
        ]
    )

    with patch("custom_components.caruna_plus.history.EMPTY_HISTORY_MONTHS", 2):
        oldest = await async_find_oldest_energy_date(
            client, "test-asset", date(2026, 12, 29)
        )

    assert oldest == date(2026, 10, 5)
    assert client.async_get_monthly_energy.await_count == 5
    assert client.async_get_monthly_energy.await_args_list[0].args == (
        "test-asset",
        2026,
        12,
    )
    assert client.async_get_monthly_energy.await_args_list[2].args == (
        "test-asset",
        2026,
        10,
    )


async def test_oldest_discovery_handles_year_rollover() -> None:
    """Month probing continues from January into December of the prior year."""
    client = Mock()
    client.async_get_monthly_energy = AsyncMock(
        side_effect=[
            (_row("2026-01-15T00:00:00+02:00", 1.0),),
            (_row("2025-12-15T00:00:00+02:00", 1.0),),
            (),
        ]
    )

    with patch("custom_components.caruna_plus.history.EMPTY_HISTORY_MONTHS", 1):
        oldest = await async_find_oldest_energy_date(
            client, "test-asset", date(2026, 1, 31)
        )

    assert oldest == date(2025, 12, 15)
    assert client.async_get_monthly_energy.await_args_list[1].args == (
        "test-asset",
        2025,
        12,
    )


async def test_oldest_discovery_continues_through_initial_empty_months() -> None:
    """Empty months do not stop discovery before any data has been found."""
    client = Mock()
    client.async_get_monthly_energy = AsyncMock(
        side_effect=[
            (),
            (),
            (_row("2026-10-01T00:00:00+03:00", 1.0),),
            (),
        ]
    )

    with (
        patch("custom_components.caruna_plus.history.EMPTY_HISTORY_MONTHS", 1),
        patch("custom_components.caruna_plus.history.MAX_HISTORY_MONTHS", 4),
    ):
        oldest = await async_find_oldest_energy_date(
            client, "test-asset", date(2026, 12, 29)
        )

    assert oldest == date(2026, 10, 1)
    assert client.async_get_monthly_energy.await_count == 4


async def test_oldest_discovery_stops_at_probe_cap() -> None:
    """The probe cap returns the oldest row found within the searched window."""
    client = Mock()
    client.async_get_monthly_energy = AsyncMock(
        side_effect=[
            (_row("2026-12-10T00:00:00+02:00", 1.0),),
            (_row("2026-11-10T00:00:00+02:00", 1.0),),
        ]
    )

    with patch("custom_components.caruna_plus.history.MAX_HISTORY_MONTHS", 2):
        oldest = await async_find_oldest_energy_date(
            client, "test-asset", date(2026, 12, 29)
        )

    assert oldest == date(2026, 11, 10)
    assert client.async_get_monthly_energy.await_count == 2


async def test_oldest_discovery_rejects_empty_history() -> None:
    """No measured rows within the probe limit is a sanitized error."""
    client = Mock()
    client.async_get_monthly_energy = AsyncMock(side_effect=[(), ()])

    with (
        patch("custom_components.caruna_plus.history.MAX_HISTORY_MONTHS", 2),
        pytest.raises(HomeAssistantError, match="no consumption data"),
    ):
        await async_find_oldest_energy_date(client, "test-asset", date(2026, 12, 29))

    assert client.async_get_monthly_energy.await_count == 2


async def test_oldest_discovery_auth_error_is_sanitized() -> None:
    """Discovery auth failures do not expose identifiers or server details."""
    client = Mock()
    client.async_get_monthly_energy = AsyncMock(
        side_effect=CarunaPlusAuthError("rejected")
    )

    with pytest.raises(HomeAssistantError) as err:
        await async_find_oldest_energy_date(client, "test-asset", date(2026, 12, 29))

    message = str(err.value)
    assert "test-asset" not in message
    assert "rejected" not in message


async def test_backfill_service_registered_and_runs(
    hass: HomeAssistant, mock_client_class, freezer
) -> None:
    """The service is registered and imports the requested range."""
    freezer.move_to(datetime(2026, 12, 30, 12, 0, tzinfo=UTC))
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
