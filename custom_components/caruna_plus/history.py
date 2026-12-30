"""Historical backfill, DST analysis, data quality, and statistics import.

Interval identity is the UTC instant of the interval start, so retries
and restarts never duplicate data: rows are deduplicated by instant
before import and the recorder upserts statistics on (statistic_id,
start).

Data quality is preserved explicitly: every fetched row stays in the
day analysis, null and negative values are counted and excluded from
import rather than silently zeroed, and duplicate instants are reported
with both the kept and the dropped row. Live DST behavior remains
unverified (SPIKE.md); the DST tests here use synthetic transition days.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta

import voluptuous as vol
from homeassistant.components.recorder.models.statistics import (
    StatisticData,
    StatisticMeanType,
    StatisticMetaData,
)
from homeassistant.components.recorder.statistics import (
    async_add_external_statistics,
)
from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.const import UnitOfEnergy
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import config_validation as cv

from .api import (
    HELSINKI,
    CarunaPlusAuthError,
    CarunaPlusClient,
    CarunaPlusConnectionError,
    CarunaPlusResponseError,
    EnergyInterval,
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
    CONF_GSRN,
    DEFAULT_BACKFILL_DAYS,
    DOMAIN,
    EMPTY_HISTORY_MONTHS,
    MAX_BACKFILL_DAYS,
    MAX_HISTORY_MONTHS,
    SERVICE_BACKFILL,
)
from .coordinator import CarunaPlusCoordinator

_LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True)
class IntervalConflict:
    """Two rows sharing one UTC instant; kept and dropped are recorded."""

    instant: datetime
    kept: EnergyInterval
    dropped: EnergyInterval


@dataclass(frozen=True)
class DayAnalysis:
    """Data-quality analysis of one day of interval rows."""

    day: date
    rows: tuple[EnergyInterval, ...]
    expected_intervals: int
    unique_rows: tuple[EnergyInterval, ...]
    duplicate_instants: tuple[IntervalConflict, ...]
    null_consumption_count: int
    negative_consumption_count: int
    status_counts: dict[int, int]


@dataclass(frozen=True)
class DayImport:
    """Result of importing one day of statistics."""

    imported: int
    cumulative: float


@dataclass(frozen=True)
class BackfillResult:
    """Summary of one backfill run for one metering point."""

    days: int
    imported: int
    conflicts: int
    nulls: int
    negatives: int
    cumulative: float = 0.0


def interval_instant(row: EnergyInterval) -> datetime:
    """Return the UTC instant of the interval start; the identity key."""
    return row.timestamp.astimezone(UTC)


def expected_intervals_for_day(day: date) -> int:
    """Return 23, 24, or 25 hourly intervals for a Helsinki calendar day."""
    start = datetime.combine(day, time.min, tzinfo=HELSINKI)
    end = datetime.combine(day + timedelta(days=1), time.min, tzinfo=HELSINKI)
    seconds = (end.astimezone(UTC) - start.astimezone(UTC)).total_seconds()
    return int(seconds / 3600)


def analyze_day(day: date, rows: tuple[EnergyInterval, ...]) -> DayAnalysis:
    """Analyze one day of rows, preserving all rows and flagging quality."""
    seen: dict[datetime, EnergyInterval] = {}
    conflicts: list[IntervalConflict] = []
    for row in rows:
        instant = interval_instant(row)
        previous = seen.get(instant)
        if previous is None:
            seen[instant] = row
            continue
        # Prefer the row with a measurement; otherwise keep the first.
        if previous.total_consumption is None and row.total_consumption is not None:
            conflicts.append(IntervalConflict(instant, kept=row, dropped=previous))
            seen[instant] = row
        else:
            conflicts.append(IntervalConflict(instant, kept=previous, dropped=row))
    unique_rows = tuple(sorted(seen.values(), key=interval_instant))
    status_counts: dict[int, int] = {}
    for row in rows:
        if row.total_status is not None:
            status_counts[row.total_status] = status_counts.get(row.total_status, 0) + 1
    return DayAnalysis(
        day=day,
        rows=rows,
        expected_intervals=expected_intervals_for_day(day),
        unique_rows=unique_rows,
        duplicate_instants=tuple(conflicts),
        null_consumption_count=sum(1 for row in rows if row.total_consumption is None),
        negative_consumption_count=sum(
            1
            for row in rows
            if row.total_consumption is not None and row.total_consumption < 0
        ),
        status_counts=status_counts,
    )


def statistic_id_for(gsrn: str) -> str:
    """Return the statistics ID for a metering point."""
    return f"{DOMAIN}:metering_{gsrn}_energy"


async def async_import_day(
    hass: HomeAssistant,
    *,
    gsrn: str,
    analysis: DayAnalysis,
    sum_baseline: float = 0.0,
) -> DayImport:
    """Import one day of intervals as external statistics.

    Idempotent: rows are keyed by UTC interval start and the recorder
    upserts on (statistic_id, start). Null and negative values are
    excluded here but remain counted in the day analysis. The cumulative
    sum starts from sum_baseline so one backfill run is deterministic:
    repeating the same range produces identical payloads.
    """
    metadata: StatisticMetaData = {
        "statistic_id": statistic_id_for(gsrn),
        "source": DOMAIN,
        "name": f"Caruna+ ****{gsrn[-4:]} energy",
        "unit_of_measurement": UnitOfEnergy.KILO_WATT_HOUR,
        "unit_class": "energy",
        "mean_type": StatisticMeanType.ARITHMETIC,
        "has_sum": True,
    }
    statistics: list[StatisticData] = []
    cumulative = sum_baseline
    for row in analysis.unique_rows:
        value = row.total_consumption
        if value is None or value < 0:
            continue
        cumulative += value
        statistics.append(
            {
                "start": interval_instant(row),
                "state": value,
                "sum": cumulative,
            }
        )
    if statistics:
        try:
            async_add_external_statistics(hass, metadata, statistics)
        except KeyError:
            raise HomeAssistantError(
                "Long-term statistics are unavailable; is the recorder running?"
            ) from None
    return DayImport(imported=len(statistics), cumulative=cumulative)


async def async_backfill_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    coordinator: CarunaPlusCoordinator,
    start: date,
    end: date,
    *,
    sum_baseline: float = 0.0,
) -> BackfillResult:
    """Fetch and import each day chronologically from the sum baseline."""
    if end < start:
        raise HomeAssistantError("Backfill end date is before the start date")
    if (end - start).days + 1 > MAX_BACKFILL_DAYS:
        raise HomeAssistantError(
            f"Backfill range is limited to {MAX_BACKFILL_DAYS} days"
        )
    gsrn = entry.data[CONF_GSRN]
    asset_id = entry.data[CONF_ASSET_ID]
    client = coordinator.client
    days = 0
    imported = 0
    conflicts = 0
    nulls = 0
    negatives = 0
    cumulative = sum_baseline
    day = start
    while day <= end:
        try:
            rows = await client.async_get_daily_energy(asset_id, day)
        except CarunaPlusAuthError:
            raise HomeAssistantError(
                "Caruna+ authentication failed; reauthenticate the integration"
            ) from None
        except (CarunaPlusConnectionError, CarunaPlusResponseError) as err:
            raise HomeAssistantError(f"Caruna+ backfill failed: {err}") from None
        analysis = analyze_day(day, rows)
        result = await async_import_day(
            hass, gsrn=gsrn, analysis=analysis, sum_baseline=cumulative
        )
        cumulative = result.cumulative
        days += 1
        imported += result.imported
        conflicts += len(analysis.duplicate_instants)
        nulls += analysis.null_consumption_count
        negatives += analysis.negative_consumption_count
        day += timedelta(days=1)
    return BackfillResult(
        days=days,
        imported=imported,
        conflicts=conflicts,
        nulls=nulls,
        negatives=negatives,
        cumulative=cumulative,
    )


async def async_backfill_chunked(
    hass: HomeAssistant,
    entry: ConfigEntry,
    coordinator: CarunaPlusCoordinator,
    start: date,
    end: date,
) -> BackfillResult:
    """Import any range chronologically in chunks of at most 62 days."""
    if end < start:
        raise HomeAssistantError("Backfill end date is before the start date")
    days = 0
    imported = 0
    conflicts = 0
    nulls = 0
    negatives = 0
    cumulative = 0.0
    chunk_start = start
    while chunk_start <= end:
        chunk_end = min(chunk_start + timedelta(days=MAX_BACKFILL_DAYS - 1), end)
        result = await async_backfill_entry(
            hass,
            entry,
            coordinator,
            chunk_start,
            chunk_end,
            sum_baseline=cumulative,
        )
        days += result.days
        imported += result.imported
        conflicts += result.conflicts
        nulls += result.nulls
        negatives += result.negatives
        cumulative = result.cumulative
        chunk_start = chunk_end + timedelta(days=1)
    return BackfillResult(
        days=days,
        imported=imported,
        conflicts=conflicts,
        nulls=nulls,
        negatives=negatives,
        cumulative=cumulative,
    )


async def async_find_oldest_energy_date(
    client: CarunaPlusClient, asset_id: str, end: date
) -> date:
    """Probe monthly data backward for the oldest importable interval."""
    year, month = end.year, end.month
    oldest: date | None = None
    empty_months = 0
    for _ in range(MAX_HISTORY_MONTHS):
        try:
            rows = await client.async_get_monthly_energy(asset_id, year, month)
        except CarunaPlusAuthError:
            raise HomeAssistantError(
                "Caruna+ authentication failed; reauthenticate the integration"
            ) from None
        except (CarunaPlusConnectionError, CarunaPlusResponseError) as err:
            raise HomeAssistantError(
                f"Caruna+ history discovery failed: {err}"
            ) from None
        measured = [
            row
            for row in rows
            if row.total_consumption is not None and row.total_consumption >= 0
        ]
        if measured:
            empty_months = 0
            month_oldest = min(
                row.timestamp.astimezone(HELSINKI).date() for row in measured
            )
            if oldest is None or month_oldest < oldest:
                oldest = month_oldest
        else:
            empty_months += 1
            if oldest is not None and empty_months >= EMPTY_HISTORY_MONTHS:
                break
        if month == 1:
            year, month = year - 1, 12
        else:
            month -= 1
    if oldest is None:
        raise HomeAssistantError("Caruna+ history discovery found no consumption data")
    return oldest


async def async_validate_backfill_end(
    client: CarunaPlusClient, asset_id: str, day: date
) -> None:
    """Require a complete latest day before marking automatic completion."""
    try:
        rows = await client.async_get_daily_energy(asset_id, day)
    except CarunaPlusAuthError:
        raise HomeAssistantError(
            "Caruna+ authentication failed; reauthenticate the integration"
        ) from None
    except (CarunaPlusConnectionError, CarunaPlusResponseError) as err:
        raise HomeAssistantError(
            f"Caruna+ backfill end validation failed: {err}"
        ) from None
    analysis = analyze_day(day, rows)
    if (
        len(analysis.unique_rows) != analysis.expected_intervals
        or analysis.null_consumption_count > 0
    ):
        raise HomeAssistantError(
            "Caruna+ latest day is incomplete; automatic backfill was not completed"
        )


def is_automatic_backfill_due(entry: ConfigEntry) -> bool:
    """Return whether an enabled run is due for the current end date."""
    mode = entry.options.get(CONF_BACKFILL_MODE, BACKFILL_DISABLED)
    if mode not in (BACKFILL_RECENT, BACKFILL_ALL):
        return False
    if entry.data.get(CONF_BACKFILL_COMPLETED):
        return False
    end = datetime.now(HELSINKI).date() - timedelta(days=1)
    return entry.data.get(CONF_BACKFILL_ATTEMPTED) != end.isoformat()


async def async_automatic_backfill(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Run the configured one-time backfill and record its completion."""
    if not is_automatic_backfill_due(entry):
        return
    mode = entry.options[CONF_BACKFILL_MODE]
    end = datetime.now(HELSINKI).date() - timedelta(days=1)
    coordinator = getattr(entry, "runtime_data", None)
    if coordinator is None:
        return
    try:
        hass.config_entries.async_update_entry(
            entry,
            data={**entry.data, CONF_BACKFILL_ATTEMPTED: end.isoformat()},
        )
        await async_validate_backfill_end(
            coordinator.client, entry.data[CONF_ASSET_ID], end
        )
        if mode == BACKFILL_RECENT:
            days = entry.options.get(CONF_BACKFILL_DAYS, DEFAULT_BACKFILL_DAYS)
            start = end - timedelta(days=days - 1)
        else:
            start = await async_find_oldest_energy_date(
                coordinator.client, entry.data[CONF_ASSET_ID], end
            )
        result = await async_backfill_chunked(hass, entry, coordinator, start, end)
        hass.config_entries.async_update_entry(
            entry,
            data={**entry.data, CONF_BACKFILL_COMPLETED: end.isoformat()},
        )
    except HomeAssistantError as err:
        _LOGGER.warning("Caruna+ automatic backfill failed: %s", err)
        return
    except Exception as err:
        _LOGGER.warning(
            "Caruna+ automatic backfill failed unexpectedly (%s)",
            type(err).__name__,
        )
        return
    _LOGGER.info(
        "Caruna+ automatic backfill finished: %s days, %s intervals imported, "
        "%s duplicate instants, %s nulls, %s negatives",
        result.days,
        result.imported,
        result.conflicts,
        result.nulls,
        result.negatives,
    )


BACKFILL_SCHEMA = vol.Schema(
    {
        vol.Optional("start_date"): cv.date,
        vol.Optional("end_date"): cv.date,
    }
)


async def _async_handle_backfill(hass: HomeAssistant, call: ServiceCall) -> None:
    """Run a backfill for every loaded Caruna+ entry."""
    today = datetime.now(HELSINKI).date()
    end = call.data.get("end_date") or (today - timedelta(days=1))
    start = call.data.get("start_date") or (
        end - timedelta(days=DEFAULT_BACKFILL_DAYS - 1)
    )
    if end > today:
        raise HomeAssistantError("Backfill end date cannot be in the future")
    for entry in hass.config_entries.async_entries(DOMAIN):
        if entry.state is not ConfigEntryState.LOADED:
            continue
        coordinator = getattr(entry, "runtime_data", None)
        if coordinator is None:
            continue
        result = await async_backfill_entry(hass, entry, coordinator, start, end)
        _LOGGER.info(
            "Caruna+ backfill finished: %s days, %s intervals imported, "
            "%s duplicate instants, %s nulls, %s negatives",
            result.days,
            result.imported,
            result.conflicts,
            result.nulls,
            result.negatives,
        )


def async_register_backfill_service(hass: HomeAssistant) -> None:
    """Register the backfill service once per Home Assistant instance."""
    if hass.services.has_service(DOMAIN, SERVICE_BACKFILL):
        return

    async def _handle(call: ServiceCall) -> None:
        await _async_handle_backfill(hass, call)

    hass.services.async_register(
        DOMAIN, SERVICE_BACKFILL, _handle, schema=BACKFILL_SCHEMA
    )
