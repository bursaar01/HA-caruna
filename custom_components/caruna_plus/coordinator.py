"""Data update coordinator for the Caruna+ integration."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_SCAN_INTERVAL
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import (
    DataUpdateCoordinator,
    UpdateFailed,
)

from .api import (
    HELSINKI,
    CarunaPlusAuthError,
    CarunaPlusClient,
    CarunaPlusConnectionError,
    CarunaPlusResponseError,
    EnergyInterval,
)
from .const import (
    CONF_ASSET_ID,
    DAILY_UPDATE_WINDOW_HOUR,
    DEFAULT_SCAN_INTERVAL_MINUTES,
    DOMAIN,
    MAX_MONTH_LOOKBACK,
    RETRY_SCAN_INTERVAL_MINUTES,
)

_LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True)
class CarunaPlusData:
    """Latest fetched consumption data for one metering point."""

    day: date | None
    hourly: tuple[EnergyInterval, ...]
    daily_total: float | None
    daily_status: int | None

    @property
    def latest_interval(self) -> EnergyInterval | None:
        """Return the final interval row of the day, if any."""
        if not self.hourly:
            return None
        return max(self.hourly, key=lambda row: row.timestamp)


def _shift_month(year: int, month: int, lookback: int) -> tuple[int, int]:
    """Shift a year and month back by the given number of months."""
    index = year * 12 + (month - 1) - lookback
    return index // 12, index % 12 + 1


class CarunaPlusCoordinator(DataUpdateCoordinator[CarunaPlusData]):
    """Fetch latest Caruna+ consumption on a low-frequency schedule."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        client: CarunaPlusClient,
    ) -> None:
        """Store the client and entry; scan interval comes from options."""
        self.client = client
        self._entry = entry
        self._asset_id = entry.data[CONF_ASSET_ID]
        scan_minutes = entry.options.get(
            CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL_MINUTES
        )
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=DOMAIN,
            update_interval=timedelta(minutes=scan_minutes),
        )

    async def _async_update_data(self) -> CarunaPlusData:
        """Fetch the latest consumption and set the next interval."""
        try:
            data = await self._async_fetch()
        except CarunaPlusAuthError as err:
            # Persistent token or credential rejection: start UI reauth.
            raise ConfigEntryAuthFailed from err
        except (CarunaPlusConnectionError, CarunaPlusResponseError) as err:
            raise UpdateFailed(f"Error fetching Caruna+ data: {err}") from err
        self.update_interval = self._next_interval(data)
        return data

    async def _async_fetch(self) -> CarunaPlusData:
        """Fetch monthly rows, pick the latest measured day, then hourly."""
        now = datetime.now(HELSINKI)
        day: date | None = None
        daily_total: float | None = None
        daily_status: int | None = None
        for lookback in range(MAX_MONTH_LOOKBACK):
            year, month = _shift_month(now.year, now.month, lookback)
            month_rows = await self.client.async_get_monthly_energy(
                self._asset_id, year, month
            )
            measured = [
                row for row in month_rows if row.total_consumption is not None
            ]
            if measured:
                latest = max(measured, key=lambda row: row.timestamp)
                day = latest.timestamp.astimezone(HELSINKI).date()
                daily_total = latest.total_consumption
                daily_status = latest.total_status
                break
        hourly: tuple[EnergyInterval, ...] = ()
        if day is not None:
            hourly = await self.client.async_get_daily_energy(
                self._asset_id, day
            )
        return CarunaPlusData(
            day=day,
            hourly=hourly,
            daily_total=daily_total,
            daily_status=daily_status,
        )

    def _next_interval(self, data: CarunaPlusData) -> timedelta:
        """Return the scan interval with a targeted retry after the window.

        Caruna+ normally publishes the previous day by about 15:00
        Helsinki time. While the previous day is still missing after
        that window, poll more frequently until the data arrives;
        otherwise use the configured low-frequency interval.
        """
        base = timedelta(
            minutes=self._entry.options.get(
                CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL_MINUTES
            )
        )
        now = datetime.now(HELSINKI)
        yesterday = now.date() - timedelta(days=1)
        stale = data.day is None or data.day < yesterday
        if stale and now.hour >= DAILY_UPDATE_WINDOW_HOUR:
            return timedelta(minutes=RETRY_SCAN_INTERVAL_MINUTES)
        return base
