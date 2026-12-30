"""Integration tests for the Caruna+ sensor entities."""

from datetime import datetime, timezone
from unittest.mock import AsyncMock, patch

from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME, UnitOfEnergy
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.caruna_plus.api import (
    Account,
    CarunaPlusAuthError,
    CarunaPlusConnectionError,
    MeteringPoint,
)
from custom_components.caruna_plus.const import (
    CONF_ASSET_ID,
    CONF_CUSTOMER_ID,
    CONF_GSRN,
    DOMAIN,
)
from tests.conftest import DEFAULT_HOURLY, DEFAULT_MONTHLY

GSRN = "10000000000000000001"

ENTRY_DATA = {
    CONF_USERNAME: "test-user",
    CONF_PASSWORD: "test-password",
    CONF_CUSTOMER_ID: "test-customer",
    CONF_ASSET_ID: "test-asset",
    CONF_GSRN: GSRN,
}


def _entry() -> MockConfigEntry:
    """Return a mock config entry for sensor tests."""
    return MockConfigEntry(domain=DOMAIN, unique_id=GSRN, data=dict(ENTRY_DATA))


async def _setup(hass: HomeAssistant) -> MockConfigEntry:
    """Add and set up a mock config entry."""
    entry = _entry()
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    return entry


def _entity_id(hass: HomeAssistant, key: str) -> str:
    """Resolve the entity ID for a unique ID key."""
    registry = er.async_get(hass)
    entity_id = registry.async_get_entity_id("sensor", DOMAIN, f"{GSRN}_{key}")
    assert entity_id is not None
    return entity_id


async def test_sensors_created_with_stable_unique_ids(
    hass, mock_client_class, freezer
) -> None:
    """Setup creates sensors with GSRN unique IDs and canned values."""
    freezer.move_to(datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc))
    await _setup(hass)

    hourly = hass.states.get(_entity_id(hass, "hourly_consumption"))
    assert hourly.state == "0.27"
    assert hourly.attributes["unit_of_measurement"] == UnitOfEnergy.KILO_WATT_HOUR
    assert hourly.attributes["interval_start"] == "2026-12-29T23:00:00+02:00"
    assert hourly.attributes["invoiced_consumption"] == 0.27
    assert hourly.attributes["total_status"] == 150
    assert hourly.attributes["invoiced_status"] == 150

    daily = hass.states.get(_entity_id(hass, "daily_consumption"))
    assert daily.state == "8.5"
    assert daily.attributes["day"] == "2026-12-29"
    assert daily.attributes["total_status"] == 150

    latest = hass.states.get(_entity_id(hass, "latest_interval"))
    # HA renders timestamp device class states normalized to UTC.
    assert latest.state == "2026-12-29T21:00:00+00:00"


async def test_sensors_unavailable_on_update_failure(
    hass, mock_client_class, freezer
) -> None:
    """A failed refresh marks the entities unavailable."""
    freezer.move_to(datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc))
    entry = await _setup(hass)
    mock_client_class.return_value.async_get_monthly_energy = AsyncMock(
        side_effect=CarunaPlusConnectionError("offline")
    )

    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()

    hourly = hass.states.get(_entity_id(hass, "hourly_consumption"))
    assert hourly.state == "unavailable"
    daily = hass.states.get(_entity_id(hass, "daily_consumption"))
    assert daily.state == "unavailable"


async def test_entities_survive_reload(hass, mock_client_class, freezer) -> None:
    """Unload and setup again recreates the same entities and IDs."""
    freezer.move_to(datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc))
    entry = await _setup(hass)
    hourly_id = _entity_id(hass, "hourly_consumption")

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.NOT_LOADED

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    assert _entity_id(hass, "hourly_consumption") == hourly_id
    assert hass.states.get(hourly_id).state == "0.27"


async def test_auth_failure_starts_reauth_and_recovers(
    hass, mock_client_class, freezer
) -> None:
    """Auth failure during setup starts reauth; completing it recovers."""
    freezer.move_to(datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc))
    mock_client_class.return_value.async_get_monthly_energy = AsyncMock(
        side_effect=CarunaPlusAuthError("rejected")
    )
    entry = _entry()
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.SETUP_ERROR
    flows = hass.config_entries.flow.async_progress()
    reauth = [f for f in flows if f["context"].get("source") == "reauth"]
    assert len(reauth) == 1

    # The setup client recovers once credentials are updated.
    mock_client_class.return_value.async_get_monthly_energy = AsyncMock(
        return_value=DEFAULT_MONTHLY
    )
    mock_client_class.return_value.async_get_daily_energy = AsyncMock(
        return_value=DEFAULT_HOURLY
    )
    with patch(
        "custom_components.caruna_plus.config_flow.CarunaPlusClient"
    ) as flow_client_class:
        flow_client = flow_client_class.return_value
        flow_client.async_validate_account = AsyncMock(
            return_value=Account(
                customer_id="test-customer",
                metering_points=(
                    MeteringPoint(
                        gsrn=GSRN,
                        asset_id="test-asset",
                        customer_id="test-customer",
                    ),
                ),
            )
        )
        flow_client.async_close = AsyncMock()
        result = await hass.config_entries.flow.async_configure(
            reauth[0]["flow_id"],
            {CONF_USERNAME: "test-user", CONF_PASSWORD: "new-password"},
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert entry.data[CONF_PASSWORD] == "new-password"
    assert entry.state is ConfigEntryState.LOADED
    hourly = hass.states.get(_entity_id(hass, "hourly_consumption"))
    assert hourly.state == "0.27"
