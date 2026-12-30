# Caruna+ for Home Assistant

Read-only Home Assistant custom integration that retrieves historical electricity consumption for your apartment from Caruna+ and exposes it as sensors and long-term statistics.

> **Note:** Caruna+ has no official open API. This integration uses the same unofficial browser-login flow as the Caruna+ web portal. It is read-only: it never changes account data, contracts, or settings. Use it at your own risk; Caruna may change the flow at any time.

## Features

- Hourly and daily consumption sensors (interval energy in kWh)
- Latest-interval timestamp diagnostic sensor
- Configurable low-frequency polling with a targeted retry after the daily update window (previous-day data normally appears around 15:00 Europe/Helsinki)
- Automatic re-login when the opaque session token expires; UI reauthentication when credentials fail
- Backfill service that imports historical intervals into long-term statistics for the Energy Dashboard
- DST-aware interval handling (Europe/Helsinki) with duplicate instants and data-quality flags preserved

## Installation

### Marketplace (Home Assistant 2026.11 and later)

1. Open Settings, Marketplace, and add this repository as a custom repository (URL: https://github.com/bursaar01/HA-caruna). Menu labels may vary slightly between versions.
2. Select Install; Home Assistant takes you straight into the Caruna+ setup flow.

### HACS (Home Assistant 2026.10 and earlier)

1. Add this repository as a custom repository in HACS (category: Integration).
2. Install "Caruna+" and restart Home Assistant.

### Manual

1. Copy `custom_components/caruna_plus` into your Home Assistant `config/custom_components/` directory.
2. Restart Home Assistant.

## Configuration

1. Go to Settings, Devices and Services, Add Integration, and select **Caruna+**.
2. Enter your Caruna+ username and password. Credentials are entered only in the Home Assistant UI and stored in the config entry.
3. If several consumption metering points are found, select one. Each metering point is added as a separate entry.

Options (polling interval, 5-1440 minutes, default 30) are available from the integration entry.

## Sensors

| Sensor | Description |
| --- | --- |
| Hourly consumption | Energy of the latest hourly interval, in kWh. Attributes: interval start, invoiced consumption, raw status codes. |
| Daily consumption | Daily total for the latest day with data, in kWh. Attributes: day, raw status code. |
| Latest interval | Timestamp of the latest interval (diagnostic). |

Unique IDs and device identifiers use the stable metering-point GSRN. Device and entity names mask the GSRN to its last four characters. Null readings stay unknown rather than zero, and raw status codes are preserved as attributes.

## Backfill and the Energy Dashboard

The `caruna_plus.backfill` service imports historical intervals into long-term statistics:

1. Open Developer Tools, Actions, and select `caruna_plus.backfill`.
2. Optionally set start and end dates (default: the last 30 days ending yesterday, maximum 62 days per run).
3. In the Energy Dashboard, add a new electricity source using the statistic ID `caruna_plus:metering_<gsrn>_energy` (the full GSRN is visible in the entity registry unique IDs).

Notes:

- Repeated runs of the same range are idempotent: rows are keyed by UTC interval start and the recorder updates existing rows.
- The cumulative sum is computed per run from zero in chronological order, so backfill complete ranges from a fixed start date rather than overlapping partial ranges.
- Null and negative readings are excluded from import but counted in the integration log summary.

## Privacy and security

- Read-only: the client issues only the login requests and data GET requests observed in the Caruna+ portal. No account or data mutations are ever issued.
- Credentials stay in the Home Assistant config entry; the session token is held in memory only.
- Error messages and logs never contain credentials, tokens, cookies, addresses, or full identifiers.
- Addresses and email addresses are never used for unique IDs.

## Known limitations

- Previous-day data normally appears around 15:00 Europe/Helsinki; this is not a real-time power source.
- The session token is opaque with an observed lifetime of about 55 minutes and no refresh flow. The integration re-logs in automatically; if that fails you are asked to reauthenticate in the UI.
- Status codes are preserved raw. Status 150 was observed on all sampled rows but has no official mapping.
- Only one metering point was observed during development; multiple-point behavior is untested.
- Live DST-transition behavior is untested; handling is verified with synthetic transition days.
- Live compatibility with the current Caruna+ portal is confirmed by the user as part of release testing (see below).

## Live verification checklist

After installing in a real Home Assistant instance:

1. Add the integration with your Caruna+ credentials and confirm the sensors appear.
2. Compare the hourly and daily sensor values with the Caruna+ portal for the same day.
3. Run `caruna_plus.backfill` for a recent range and confirm the statistic appears in Developer Tools, Statistics.
4. Add the statistic to the Energy Dashboard and confirm the bars match the portal.
5. Confirm reauthentication works: update the entry credentials and reload.

## Development

```bash
uv venv --python 3.14 .venv
uv pip install --python .venv/bin/python -r requirements_test.txt
.venv/bin/python -m pytest tests -q
.venv/bin/ruff check . && .venv/bin/ruff format --check .
```

CI runs the test suite, ruff, hassfest, and HACS validation on every push and pull request.

## License

MIT, see [LICENSE](LICENSE).

