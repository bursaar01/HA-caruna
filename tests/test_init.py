"""Tests for Caruna+ config entry setup."""

from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import HomeAssistant
from homeassistant.loader import async_get_integration
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.caruna_plus.const import (
    CONF_ASSET_ID,
    CONF_CUSTOMER_ID,
    CONF_GSRN,
    DOMAIN,
)

GSRN_ONE = "10000000000000000001"

ENTRY_DATA = {
    CONF_USERNAME: "test-user",
    CONF_PASSWORD: "test-password",
    CONF_CUSTOMER_ID: "test-customer",
    CONF_ASSET_ID: "test-asset",
    CONF_GSRN: GSRN_ONE,
}


def _mock_entry() -> MockConfigEntry:
    """Return a mock config entry with fake, non-secret values."""
    return MockConfigEntry(
        domain=DOMAIN,
        unique_id=GSRN_ONE,
        data=dict(ENTRY_DATA),
    )


async def test_integration_loads(hass: HomeAssistant) -> None:
    """Home Assistant resolves the integration and reads its manifest."""
    integration = await async_get_integration(hass, DOMAIN)

    assert integration.manifest["domain"] == DOMAIN
    assert integration.manifest["name"] == "Caruna+"
    assert integration.manifest["config_flow"] is True
    assert integration.manifest["version"] == "0.3.0"


async def test_setup_and_unload_entry(
    hass: HomeAssistant, mock_client_class
) -> None:
    """A config entry sets up and unloads cleanly."""
    entry = _mock_entry()
    entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.NOT_LOADED
    mock_client_class.return_value.async_close.assert_awaited()
