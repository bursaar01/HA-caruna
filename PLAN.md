# Caruna+ Home Assistant Integration Plan

## Status

Phase 0 completed on 2026-12-30. See [SPIKE.md](SPIKE.md) for the sanitized evidence and verification log. The user confirmed the portal values, kWh unit, latest interval, and absence of estimated/corrected readings, and accepted reauthentication-only token handling plus the recorded browser deviation. Decision: **conditional GO for Phase 1**.

Phase 1 (scaffold) completed on 2026-12-30. Delivered: the integration skeleton in `custom_components/caruna_plus/` (`__init__.py`, `const.py`, `manifest.json`, `config_flow.py`, `api.py`, `strings.json`, `translations/en.json`), `hacs.json`, and the test harness (`tests/`, `pytest.ini`, `requirements_test.txt`). The config flow covers credential input, account validation, metering-point selection, duplicate abort, and reauthentication. It talks to the client boundary in `api.py`; the network implementation is phase 2 scope, so account validation is verified against that boundary in the harness and live validation against Caruna+ becomes possible when the phase 2 client lands. Home Assistant loads the integration (manifest resolution plus config-entry setup and unload). Development environment fixed: Python 3.14.9 venv in `.venv`, Home Assistant 2026.10.4, pytest 9.0.3, pytest-homeassistant-custom-component 0.13.375. Next: phase 2 (client).

### Phase 1 verification evidence

| Check | Command | Exit | Evidence |
| --- | --- | ---: | --- |
| Test suite | `.venv/bin/python -m pytest tests -q` from the repo root | 0 | `11 passed in 0.22s` |
| Clean-room repro from pins | `TMP=/private/var/folders/rv/78w1jnxd1jd5y6nzgvg9h8w00000gn/T/opencode/caruna-phase1-verify`; `uv venv --python 3.14 "$TMP"`; `uv pip install --python "$TMP/bin/python" -r requirements_test.txt`; `"$TMP/bin/python" -m pytest tests -q` | 0 | `11 passed in 0.19s`; 152 packages installed from `requirements_test.txt` alone; temp venv removed after the run |

Environment note: the first dependency resolve pulled habluetooth 10.0.1, newer than the HA 2026.10.4 bluetooth manifest pin (7.1.2), which broke the pytest-homeassistant-custom-component autouse Bluetooth fixture (`habluetooth.util.recover_adapter` no longer exists). `requirements_test.txt` therefore pins the bluetooth stack to the HA 2026.10.4 manifest versions (habluetooth 7.1.2, bluetooth-auto-recovery 1.6.4, bleak 3.0.2, bluetooth-adapters 2.4.0, bleak-retry-connector 4.7.1, bluetooth-data-tools 1.29.24); the clean-room repro above verifies those pins. Test coverage: integration load and manifest, entry setup/unload, user flow success (single and multiple metering points), invalid auth, connection failure, unknown error, no metering points, already configured, reauth success, reauth invalid auth.

Phase 2 (client) completed on 2026-12-30. `api.py` now implements the full async client: the spike-verified login flow (authorization login, OAuth2 authorize page, Wicket credential form, commonauth redirect hops, token exchange), an opaque token cache with expiry margin and silent re-login, one re-login retry on HTTP 403, consumption metering point discovery, daily and monthly energy queries, and normalization that preserves nulls, raw status codes, and timestamp offsets (naive timestamps localize to Europe/Helsinki, never UTC). Errors are sanitized (step names and HTTP statuses only; no URLs, identifiers, tokens, or payload fragments) and the client issues only auth POSTs and data GETs. The config flow closes the client after validation. Contract tests run against sanitized fixtures in `tests/fixtures/`; live compatibility is still not claimed (phase 5 live smoke test), and multiple-point, live-DST, and true expired-token behavior remain unverified per the spike constraints. Test requirements are unchanged from phase 1 (no new dependencies; aiohttp comes with Home Assistant). Next: phase 3 (entities).

### Phase 2 verification evidence

| Check | Command | Exit | Evidence |
| --- | --- | ---: | --- |
| Full test suite | `.venv/bin/python -m pytest tests -q` from the repo root | 0 | `23 passed in 0.36s` (11 phase 1 + 12 phase 2 contract tests) |
| Client compile check | `.venv/bin/python -m py_compile custom_components/caruna_plus/api.py custom_components/caruna_plus/config_flow.py` | 0 | `COMPILE_OK` |

Phase 2 contract coverage: full login flow request sequence including the token exchange body, discovery filtering to consumption metering points, bearer header on data GETs, token cache reuse, expiry-triggered re-login under frozen time, daily and monthly query parameters, null and raw-status preservation, naive-timestamp Helsinki localization, transient and persistent 403 handling, sanitized connection and payload errors, and a read-only request audit (no PUT/PATCH/DELETE, no campaign-seen mutation).

Phase 3 (entities) completed on 2026-12-30. Added `coordinator.py` (DataUpdateCoordinator with monthly-then-daily fetch, latest-measured-day selection with one-month lookback, low-frequency configurable polling, a targeted 10-minute retry while the previous day is missing after the 15:00 Helsinki update window, ConfigEntryAuthFailed on persistent auth rejection, and UpdateFailed on connection or payload errors), `entity.py` (shared base with GSRN-based unique IDs and masked device names), `sensor.py` (hourly consumption, daily consumption, and a latest-interval timestamp diagnostic; raw statuses and interval metadata as attributes), an options flow for the polling interval with automatic reload, and runtime setup in `__init__.py` (client lifecycle, first refresh, platform forward, unload closes the client session). Verified: entities update with canned data, go unavailable on refresh failure, survive unload and re-setup with identical unique IDs and values, and a full reauth loop recovers from an auth failure during setup. Next: phase 4 (history).

### Phase 3 verification evidence

| Check | Command | Exit | Evidence |
| --- | --- | ---: | --- |
| Full test suite | `.venv/bin/python -m pytest tests -q` from the repo root | 0 | `37 passed in 0.60s` (23 phase 1-2 + 9 coordinator + 4 sensor + 1 options); no warnings |

Phase 3 notes: HA 2026.10 rejects state class measurement together with device class energy, so the consumption sensors carry no state class until the phase 4 statistics design (interval energy must not be TOTAL_INCREASING). HA renders timestamp sensor states normalized to UTC. After unload, HA 2026.10 keeps a restored placeholder state, so restart survival is asserted via re-setup with identical unique IDs and values.

Phase 4 (history) completed on 2026-12-30. Added `history.py` with DST-aware day analysis (expected 23/24/25 intervals per Helsinki calendar day, duplicate-instant detection across differing UTC offsets with kept/dropped rows recorded, null and negative counting, raw status counts), a statistics import that sends dashboard-ready external statistics (metadata with source, unit_class energy, mean_type, has_sum; rows keyed by UTC interval start with state and cumulative sum), and a `caruna_plus.backfill` service (`services.yaml`) that imports a date range chronologically per loaded entry with a 62-day cap and sanitized errors. Statistics support is implemented as recorder external-statistics import via the backfill service, separate from the live sensors, which intentionally keep no state class because interval energy must not be TOTAL_INCREASING; the Energy Dashboard consumes the imported statistic ID `caruna_plus:metering_<gsrn>_energy`. Idempotency: rows are deduplicated by UTC instant and the recorder upserts on (statistic_id, start); repeated runs of the same range produce identical payloads (tested). Known limitations recorded honestly: the cumulative sum is deterministic per run (baseline 0, chronological), so overlapping different ranges can produce inconsistent sums and users should backfill complete ranges from a fixed start; null and negative values are excluded from import but counted in the analysis; live DST behavior and live Energy Dashboard validation remain unverified and are phase 5 live-smoke scope, with DST handling verified here on synthetic transition days per the spike approach. Next: phase 5 (release).

### Phase 4 verification evidence

| Check | Command | Exit | Evidence |
| --- | --- | ---: | --- |
| Full test suite | `.venv/bin/python -m pytest tests -q` from the repo root | 0 | `47 passed in 0.79s` (37 phase 1-3 + 10 history); no warnings |

Phase 4 coverage: expected interval counts for normal, spring-forward (2026-03-29, 23) and autumn-back (2026-10-25, 25) Helsinki days; duplicate-instant detection and measured-row preference; null, negative, and raw-status preservation; statistics metadata and row shape including UTC starts and cumulative sums; chronological multi-day accumulation; identical repeated runs; range validation before any request; sanitized auth errors; service registration and an end-to-end service call.

Phase 5 (release) preparation completed on 2026-12-30; the live read-only smoke test is pending user execution. Added `README.md` (installation, configuration, sensors, backfill and Energy Dashboard usage, privacy notes, known limitations, and a live verification checklist), `pyproject.toml` with ruff configuration, and three CI workflows (`.github/workflows/test.yaml` running pytest and ruff on Python 3.14, `hassfest.yaml`, `hacs.yaml`). Manifest metadata required by hassfest was added (documentation, issue_tracker, codeowners derived from the repository remote). Version bumped to 0.5.0; 1.0.0 should follow a successful live smoke test. Next: the user executes the live verification checklist in `README.md`; phase 5 is complete once sampled values match Caruna+.

### Phase 5 verification evidence

| Check | Command | Exit | Evidence |
| --- | --- | ---: | --- |
| Full test suite | `.venv/bin/python -m pytest tests -q` from the repo root | 0 | `47 passed` |
| Lint | `.venv/bin/ruff check .` | 0 | `All checks passed!` (43 issues auto-fixed, mechanical only: UTC alias, builtin TimeoutError, import order, formatting) |
| Format | `.venv/bin/ruff format --check .` | 0 | all files formatted |
| Structure validation | local script checking manifest required keys, hacs.json, strings.json and en.json parity, services.yaml and workflow YAML parsing, README presence | 0 | `STRUCTURE_OK` |

CI note: the workflows run on GitHub after push. `gh` is not installed locally, so workflow results are reviewed in the GitHub Actions tab. hassfest and HACS validation run in CI only; the local structure script covers their static requirements.

Release iteration log: HA 2026.11 replaced the HACS custom integration with the built-in Marketplace; repo-side tooling (hacs.json, hacs/action, hacs/default) continues as part of Marketplace. hacs.json minimum HA version bumped to 2026.12.0 and README gained Marketplace install instructions; the local test harness still pins HA 2026.10.4 (latest pytest-homeassistant-custom-component 0.13.375), so 2026.12 verification rests on the live smoke test. A 2026.12 breaking change (data entry flows must return FlowResultType enums) was checked and already complied with. Commit `15a8d5d` fixed hassfest (recorder `after_dependencies` and `CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)`); hassfest and Test now pass on GitHub. HACS validation additionally requires public-repo metadata: description and topics are set by the user in GitHub Settings, the license is added as an MIT `LICENSE` file, and a placeholder brand icon is added at `custom_components/caruna_plus/brand/icon.png` (replaceable artwork). The manifest gained `categories: ["energy.meters_monitoring"]` for Marketplace catalog data, and the HACS workflow gained `workflow_dispatch` for manual re-runs. hacs/action@main is confirmed as the Marketplace validation action itself.

Live iteration log: the first HA 2026.12.4 setup attempts exposed two client contract mismatches. Commit `75318cc` added sanitized config-flow failure logging, `dd13228` replaced fragile Wicket redirect slicing with standard URL resolution, and `4cc134f` added numeric `expiresAt` epoch seconds/milliseconds support matching the phase-0 wrapper. The redirect fix advanced the live flow to token exchange; the numeric-expiry fix awaits the next live retry. Automatic backfill now uses a dropdown: **Disabled** (default), **Recent days** (`1-62`), or **All available history**, editable during setup and later from Options. All-history mode probes up to 240 months backward, stops after 12 consecutive empty months once data is found, and imports oldest-first in 62-day chunks with continuous cumulative sums. A config-entry background task plus completion and attempt markers prevent successful repeats and same-day failure retries; later end dates remain eligible, and effective option changes clear both markers while polling-only or irrelevant changes preserve them. Automatic runs preflight the latest day and leave the completion marker unset when it is unpublished or partial. Expected failures are sanitized, unexpected task errors log only the exception type, and the manual service remains unchanged. Overlapping manual and automatic writers can conflict on cumulative sums, so the documentation requires non-overlapping ranges and notes recorder last-writer-wins behavior. Empty-month behavior and retention limits remain live-verification items. Local verification for this change: `81 passed`, ruff lint and format clean.

## 1. Objective

Build a read-only, HACS-compatible Home Assistant custom integration that retrieves historical electricity consumption for the user's apartment from Caruna+ and exposes it as Home Assistant sensors and long-term statistics.

The first release targets hourly and daily consumption history. Caruna+ normally makes the previous day's data available by approximately 15:00; this is not a real-time power source.

## 2. Decisions and scope

### Source decision

| Source | Decision | Reason |
| --- | --- | --- |
| Caruna+ | Selected for v1 | Provides apartment-level hourly/daily history, but uses an unofficial browser-login/API flow that must be validated |
| Fingrid open data at data.fingrid.fi | Not a household data source | Its API key provides access to public or aggregated datasets, not the user's metering point |
| ENTSO-E Transparency Platform | Not a household data source | Provides market/grid data such as system load, generation, prices, and transmission data |
| Fingrid Datahub | Fallback if Caruna+ is not viable | Official customer-data channel, but programmatic access requires the appropriate authorised party/interface and customer authorisation |
| Meter HAN/P1 | Deferred | Real-time monitoring requires compatible local hardware and is a separate workstream |

### In scope for v1

- Read-only access to the user's own Caruna+ account
- Authentication and reauthentication through the Home Assistant UI
- Metering-point discovery and selection
- Latest available hourly consumption
- Latest available daily consumption
- Historical backfill with idempotent imports
- Correct Europe/Helsinki timestamp handling, including DST transitions
- HACS packaging, documentation, and automated tests

### Out of scope for v1

- Real-time power or current instantaneous demand
- Fingrid open-data and ENTSO-E sensors
- Solar production/export unless the spike confirms it and the scope is explicitly expanded
- Changes to Caruna contracts, assets, metering points, or account settings
- Bypassing MFA, CAPTCHA, access controls, or Caruna's terms

## 3. Mandatory gate: read-only Caruna+ spike

Implementation must not start until this gate produces a sanitized report and an explicit go decision.

### Safety constraints

- Use the user's own account locally. Never request credentials in chat or commit them to the repository.
- Treat HAR files, cookies, tokens, and raw responses as secrets.
- Authentication requests and data GET requests are allowed; no Caruna data or account mutations are allowed.
- Use a small number of requests and avoid aggressive polling or repeated logins.
- Stop if automated access is prohibited or security controls cannot be handled legitimately.

### Procedure

1. Use a clean browser profile and open Developer Tools → Network. Enable Preserve log and Disable cache.
2. Log in to Caruna+ manually and record the redirect, form, and token-exchange sequence. Record field names and status codes, not secret values.
3. Open the consumption views and identify the profile/customer, metering-point discovery, and energy requests.
4. Capture one hourly-day response and one daily/month response. Record request parameters, response schemas, units, and interval timestamps.
5. Inspect token expiry locally, including expiry response fields or JWT exp where present. Record normal renewal behavior and expired-token responses without repeatedly logging in.
6. Record metering-point count, types, stable identifiers, and multiple-point behavior. Redact customer numbers, GSRNs, asset IDs, addresses, and coordinates from shared evidence.
7. Compare sampled values and the latest available interval with the Caruna+ portal.
8. If testing an existing Python client, use a disposable virtual environment and record the repository commit and dependency versions. Provide credentials through local environment variables only.
9. Produce a sanitized spike report and delete raw captures after fixtures have been sanitized.

### Required spike evidence

- Current login sequence and any MFA/CAPTCHA or terms constraints
- Token issue, expiry, renewal, and reauthentication behavior
- Metering-point discovery result with identifiers redacted
- Hourly and daily request parameters and response schemas
- Latest available data compared with the portal
- Timestamp, DST, null, estimated, corrected, and anomalous-value observations
- Exact read-only requests used
- Explicit go/no-go decision and remaining questions

### Go/no-go criteria

Proceed only if authentication can be handled legitimately, token renewal is understood, metering points are discoverable, hourly/daily semantics are clear, and sampled values match the portal. Otherwise stop and evaluate an authorised Datahub route or manual export rather than bypassing controls.

## 4. Proposed architecture

Flow: Caruna+ → isolated async client → normalized data models → DataUpdateCoordinator → Home Assistant entities and statistics.

Planned structure:

- custom_components/caruna_plus/__init__.py — config-entry setup and teardown
- custom_components/caruna_plus/api.py — authentication, discovery, energy queries, and normalized models
- custom_components/caruna_plus/config_flow.py — account validation, metering-point selection, options, and reauth
- custom_components/caruna_plus/coordinator.py — polling, backoff, availability, and token-error handling
- custom_components/caruna_plus/entity.py — shared device and entity behavior
- custom_components/caruna_plus/sensor.py — consumption and diagnostic sensors
- custom_components/caruna_plus/const.py — integration constants
- custom_components/caruna_plus/manifest.json — integration metadata and dependencies
- custom_components/caruna_plus/strings.json and translations/ — UI text
- custom_components/caruna_plus/services.yaml — backfill service definition if implemented
- tests/ — client contract, config-flow, coordinator, entity, and backfill tests
- hacs.json and README.md — distribution and user documentation

The client must remain independent of Home Assistant entity logic so the unofficial authentication implementation can be replaced without rewriting sensors.

## 5. Data and entity requirements

- Treat Caruna values as interval energy in kWh, not instantaneous power in kW or necessarily cumulative register readings.
- Do not apply TOTAL_INCREASING to resetting hourly interval values. Design cumulative/statistics entities separately and validate them with the Energy Dashboard.
- Use stable GSRN/asset identifiers for unique IDs, never addresses or email addresses.
- Convert UTC timestamps correctly for Europe/Helsinki and handle DST gaps and duplicate intervals.
- Key backfill by metering point and interval start so retries and restarts do not duplicate data.
- Preserve null, estimated, corrected, and suspicious readings explicitly; do not silently convert them to zero or discard them using an arbitrary threshold.
- Use low-frequency configurable polling with a targeted retry after Caruna's normal daily update window.
- Never log credentials, tokens, cookies, or sensitive raw payloads.

## 6. Delivery phases

| Phase | Work | Exit criteria |
| --- | --- | --- |
| 0. Spike | Complete the read-only investigation above | Sanitized report, portal comparison, and explicit go decision |
| 1. Scaffold | Create the integration skeleton, manifest, config flow, and test harness | Home Assistant loads the integration and validates an account through the UI |
| 2. Client | Implement async auth, token cache, discovery, energy queries, normalization, errors, and redaction | Contract tests pass against sanitized fixtures |
| 3. Entities | Add coordinator, options, sensors, stable unique IDs, and availability | Entities update correctly and survive restart |
| 4. History | Add backfill, DST handling, data-quality handling, and statistics support | Repeated imports are idempotent and Energy Dashboard behavior is validated |
| 5. Release | Add docs, CI, linting, HACS validation, and final live read-only smoke test | Required checks pass and sampled values match Caruna+ |

## 7. Verification plan

| Claim | Minimum evidence | Owner |
| --- | --- | --- |
| The current Caruna+ flow and payloads are understood | Sanitized spike report and portal comparison | Creation session |
| Authentication and reauth are secure and reliable | Config-flow/reauth tests, expired-token tests, and log review | Implementation plus reviewer |
| Returned consumption is accurate | Mocked contract tests plus a live sampled comparison with Caruna+ | Implementation plus user |
| History and statistics are correct | DST, null, restart, repeated-backfill, and Energy Dashboard checks | Implementation plus reviewer |
| The integration is releasable | Exact test/lint/hassfest/HACS commands with exit statuses and logs | Creation session |

Record the exact commands, exit statuses, and relevant log/report evidence when verification is executed. Re-run affected checks after any edit.

## 8. Risks and mitigations

| Risk | Mitigation |
| --- | --- |
| Caruna changes the unofficial login flow or payloads | Isolate the client, use contract fixtures, provide clear reauth/errors, and keep the spike report current |
| Credentials or tokens leak | Use UI/local environment input, redact captures, exclude secrets from logs and fixtures, and never commit raw HAR files |
| Incorrect or anomalous readings | Compare with the portal, preserve quality flags, and quarantine suspicious values for review |
| DST or backfill duplicates | Use interval-start identity and explicit Europe/Helsinki tests |
| Incorrect Energy Dashboard statistics | Separate interval energy from cumulative statistics and validate in Home Assistant |
| Rate limiting or service downtime | Use low-frequency polling, timeouts, exponential backoff, and availability reporting |

## 9. Assumptions and open items

- The user owns the Caruna+ account and accepts the maintenance and terms risks of an unofficial API.
- V1 is consumption-only; production/export requires explicit scope expansion.
- Multiple metering points will be supported only if the spike confirms their behavior.
- The target Home Assistant version and development environment were fixed during scaffolding: Home Assistant 2026.10.4 on Python 3.14.9 (see Status).
- Existing pycaruna projects are reference material, not verified dependencies.
- No live Caruna+ compatibility claim is made until phase 0 completes.

## 10. Creation-session starting brief

Start with phase 0 only. Run the read-only spike locally with the user's account, keep all credentials and raw captures out of chat and the repository, and deliver the sanitized report with a go/no-go recommendation. Do not begin implementation until that gate is accepted.

Update 2026-12-30: phases 1 to 4 are complete and phase 5 release preparation is done; see Status. Next: the user executes the live verification checklist in README.md; phase 5 is complete once sampled values match Caruna+.

## Reference sources

- Caruna metering data: https://caruna.fi/en/customer-service-and-electrical-matters/energy-monitoring/electricity-consumption-and-evaluation-metering-data
- Fingrid open-data API instructions: https://data.fingrid.fi/en/instructions
- Fingrid Datahub: https://www.fingrid.fi/en/electricity-market/datahub/
- ENTSO-E API sitemap: https://transparencyplatform.zendesk.com/hc/en-us/articles/15692855254548-Sitemap-for-Restful-API-Integration
- Python reference client: https://github.com/Jalle19/pycaruna
- Additional reference client: https://github.com/kimmolinna/pycaruna
