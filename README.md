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
3. Optionally choose **Automatic backfill**: **Disabled** (default), **Recent days** (`1-62`), or **All available history**. Recent mode also uses the **Recent backfill days** field.
4. If several consumption metering points are found, select one. Each metering point is added as a separate entry.

Options (polling interval, 5-1440 minutes, default 30, and automatic backfill mode/range) are available from the integration entry. Changing the effective backfill mode or range clears its completion and attempt markers and schedules a new run; polling-only or irrelevant field changes preserve them.

## Sensors

| Sensor | Description |
| --- | --- |
| Hourly consumption | Energy of the latest hourly interval, in kWh. Attributes: interval start, invoiced consumption, raw status codes. |
| Daily consumption | Daily total for the latest day with data, in kWh. Attributes: day, raw status code. |
| Latest interval | Timestamp of the latest interval (diagnostic). |

Unique IDs and device identifiers use the stable metering-point GSRN. Device and entity names mask the GSRN to its last four characters. Null readings stay unknown rather than zero, and raw status codes are preserved as attributes.

## Backfill and the Energy Dashboard

During initial setup, **Automatic backfill** offers **Disabled** (default), **Recent days**, and **All available history**; the same settings can be changed later from the integration Options. Recent mode imports the selected `1-62` days ending yesterday. All-history mode probes monthly data backward for the oldest importable interval, then imports oldest-first in 62-day chunks with a continuous cumulative sum. This can make many read-only requests. Automatic runs first require yesterday to contain a complete set of measured intervals; an unpublished or partial latest day is not marked complete. A failed attempt is recorded once per end date: same-day restarts do not repeat it, a later end date can retry, and changing backfill options re-arms immediately. Successful completion is stored in the config entry so restarts do not repeat it. Failures are logged without blocking sensor setup.

For a manual import, the `caruna_plus.backfill` service imports historical intervals into long-term statistics:

1. Open Developer Tools, Actions, and select `caruna_plus.backfill`.
2. Optionally set start and end dates (default: the last 30 days ending yesterday, maximum 62 days per run).
3. In the Energy Dashboard, add a new electricity source using the statistic ID `caruna_plus:metering_<gsrn>_energy` (the full GSRN is visible in the entity registry unique IDs).

Notes:

- Repeated runs of the same range are idempotent: rows are keyed by UTC interval start and the recorder updates existing rows.
- The cumulative sum starts from zero at the selected range start and continues chronologically across automatic chunks. Avoid overlapping different ranges: the recorder upserts on interval start, so the last writer wins and overlapping runs can produce discontinuous sums.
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
- Automatic oldest-date discovery probes at most 240 months (20 years) and stops after 12 consecutive empty months once data has been found. Caruna empty-month responses and retention limits remain live-verification items.
- Live compatibility with the current Caruna+ portal is confirmed by the user as part of release testing (see below).

## Live verification checklist

After installing in a real Home Assistant instance:

1. Add the integration with your Caruna+ credentials and confirm the sensors appear.
2. Compare the hourly and daily sensor values with the Caruna+ portal for the same day.
3. Run `caruna_plus.backfill` for a recent range and confirm the statistic appears in Developer Tools, Statistics.
4. If automatic backfill was enabled, confirm it completes once and is not repeated after a restart.
5. Add the statistic to the Energy Dashboard and confirm the bars match the portal.
6. Confirm reauthentication works: update the entry credentials and reload.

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

