"""Constants for the Caruna+ integration."""

from homeassistant.const import Platform

DOMAIN = "caruna_plus"

CONF_ASSET_ID = "asset_id"
CONF_CUSTOMER_ID = "customer_id"
CONF_GSRN = "gsrn"

PLATFORMS: list[Platform] = [Platform.SENSOR]

DEFAULT_SCAN_INTERVAL_MINUTES = 30
RETRY_SCAN_INTERVAL_MINUTES = 10
MIN_SCAN_INTERVAL_MINUTES = 5
MAX_SCAN_INTERVAL_MINUTES = 1440
DAILY_UPDATE_WINDOW_HOUR = 15
MAX_MONTH_LOOKBACK = 2
