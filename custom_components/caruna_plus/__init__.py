"""The Caruna+ integration."""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

type CarunaPlusConfigEntry = ConfigEntry[None]


async def async_setup_entry(
    hass: HomeAssistant, entry: CarunaPlusConfigEntry
) -> bool:
    """Set up Caruna+ from a config entry.

    The API client, coordinator, sensors and statistics arrive in phases
    2 to 4 (PLAN.md section 6); the scaffold only needs setup to succeed.
    """
    return True


async def async_unload_entry(
    hass: HomeAssistant, entry: CarunaPlusConfigEntry
) -> bool:
    """Unload a Caruna+ config entry."""
    return True
