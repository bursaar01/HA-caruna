"""Consumption and diagnostic sensors for the Caruna+ integration.

State class is intentionally unset on the consumption sensors: interval
energy must not be TOTAL_INCREASING, and cumulative statistics entities
are phase 4 scope with Energy Dashboard validation (PLAN.md section 6).
"""

from __future__ import annotations

from datetime import datetime

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.const import EntityCategory, UnitOfEnergy
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import CarunaPlusConfigEntry
from .coordinator import CarunaPlusCoordinator
from .entity import CarunaPlusEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: CarunaPlusConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Caruna+ sensors from a config entry."""
    coordinator = entry.runtime_data
    async_add_entities(
        [
            CarunaPlusHourlySensor(coordinator, entry),
            CarunaPlusDailySensor(coordinator, entry),
            CarunaPlusLatestIntervalSensor(coordinator, entry),
        ]
    )


class CarunaPlusHourlySensor(CarunaPlusEntity, SensorEntity):
    """Latest hourly interval consumption in kWh."""

    _attr_device_class = SensorDeviceClass.ENERGY
    _attr_native_unit_of_measurement = UnitOfEnergy.KILO_WATT_HOUR

    def __init__(
        self, coordinator: CarunaPlusCoordinator, entry: CarunaPlusConfigEntry
    ) -> None:
        """Initialize the hourly consumption sensor."""
        super().__init__(coordinator, entry, "hourly_consumption", "Hourly consumption")

    @property
    def native_value(self) -> float | None:
        """Return the latest interval value; nulls stay unknown."""
        data = self.coordinator.data
        interval = data.latest_interval if data else None
        return interval.total_consumption if interval else None

    @property
    def extra_state_attributes(self) -> dict[str, object]:
        """Expose interval start, invoiced value and raw statuses."""
        data = self.coordinator.data
        interval = data.latest_interval if data else None
        if interval is None:
            return {}
        return {
            "interval_start": interval.timestamp.isoformat(),
            "invoiced_consumption": interval.invoiced_consumption,
            "total_status": interval.total_status,
            "invoiced_status": interval.invoiced_status,
        }


class CarunaPlusDailySensor(CarunaPlusEntity, SensorEntity):
    """Daily total consumption in kWh for the latest day with data."""

    _attr_device_class = SensorDeviceClass.ENERGY
    _attr_native_unit_of_measurement = UnitOfEnergy.KILO_WATT_HOUR

    def __init__(
        self, coordinator: CarunaPlusCoordinator, entry: CarunaPlusConfigEntry
    ) -> None:
        """Initialize the daily consumption sensor."""
        super().__init__(coordinator, entry, "daily_consumption", "Daily consumption")

    @property
    def native_value(self) -> float | None:
        """Return the daily total from the monthly query."""
        data = self.coordinator.data
        return data.daily_total if data else None

    @property
    def extra_state_attributes(self) -> dict[str, object]:
        """Expose the day and the raw status of the daily total."""
        data = self.coordinator.data
        if data is None or data.day is None:
            return {}
        return {
            "day": data.day.isoformat(),
            "total_status": data.daily_status,
        }


class CarunaPlusLatestIntervalSensor(CarunaPlusEntity, SensorEntity):
    """Timestamp of the latest interval, for staleness monitoring."""

    _attr_device_class = SensorDeviceClass.TIMESTAMP
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(
        self, coordinator: CarunaPlusCoordinator, entry: CarunaPlusConfigEntry
    ) -> None:
        """Initialize the latest interval timestamp sensor."""
        super().__init__(coordinator, entry, "latest_interval", "Latest interval")

    @property
    def native_value(self) -> datetime | None:
        """Return the timestamp of the latest interval row."""
        data = self.coordinator.data
        interval = data.latest_interval if data else None
        return interval.timestamp if interval else None
