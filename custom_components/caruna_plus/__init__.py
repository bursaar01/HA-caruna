"""The Caruna+ integration."""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.typing import ConfigType

from .api import CarunaPlusClient
from .const import DOMAIN, PLATFORMS
from .coordinator import CarunaPlusCoordinator
from .history import (
    async_automatic_backfill,
    async_register_backfill_service,
    is_automatic_backfill_due,
)

type CarunaPlusConfigEntry = ConfigEntry[CarunaPlusCoordinator]

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register the Caruna+ backfill service."""
    async_register_backfill_service(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: CarunaPlusConfigEntry) -> bool:
    """Set up Caruna+ from a config entry."""
    client = CarunaPlusClient(
        entry.data[CONF_USERNAME],
        entry.data[CONF_PASSWORD],
    )
    try:
        coordinator = CarunaPlusCoordinator(hass, entry, client)
        await coordinator.async_config_entry_first_refresh()
    except Exception:
        # Do not leak the client session when setup fails.
        await client.async_close()
        raise
    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    if is_automatic_backfill_due(entry):
        entry.async_create_background_task(
            hass,
            async_automatic_backfill(hass, entry),
            f"{DOMAIN} automatic backfill",
        )
    return True


async def async_unload_entry(hass: HomeAssistant, entry: CarunaPlusConfigEntry) -> bool:
    """Unload a Caruna+ config entry and close the client session."""
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        await entry.runtime_data.client.async_close()
    return unload_ok
