"""Shared entity behavior for the Caruna+ integration."""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import CONF_GSRN, DOMAIN
from .coordinator import CarunaPlusCoordinator


class CarunaPlusEntity(CoordinatorEntity[CarunaPlusCoordinator]):
    """Base entity tied to the coordinator and one metering point."""

    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: CarunaPlusCoordinator,
        entry: ConfigEntry,
        key: str,
        name: str,
    ) -> None:
        """Set the stable unique ID and device info from the GSRN."""
        super().__init__(coordinator)
        gsrn = entry.data[CONF_GSRN]
        self._attr_unique_id = f"{gsrn}_{key}"
        self._attr_name = name
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, gsrn)},
            name=f"Caruna+ ****{gsrn[-4:]}",
            manufacturer="Caruna",
            model="Consumption metering point",
        )

    @property
    def available(self) -> bool:
        """Available when the last refresh succeeded with data."""
        return super().available and self.coordinator.data is not None
