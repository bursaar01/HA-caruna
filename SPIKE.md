# Caruna+ Phase 0 Spike Report

## Decision

**Conditional GO for Phase 1, accepted by the user on 2026-12-30.**

The user confirmed that the sampled values and kWh unit match Caruna+, that 2026-12-29 23:00 +02:00 is the latest available interval, that the portal shows no estimated or corrected readings for the sampled day, and that reauthentication-only token handling and the recorded browser deviation are acceptable.

This is not a release approval or a general live-compatibility claim. No Home Assistant integration code has been implemented.

Conditions and limitations:

- Use reauthentication when the opaque token expires; no refresh flow was observed.
- Preserve raw status fields. Status 150 has no official mapping in the collected evidence.
- Only one metering point was observed; multiple-point behavior remains unverified.
- Live DST-transition and true expired-token responses remain untested.
- The integration must not issue Caruna account or data mutations.

## 1. Scope and safety

The spike used the user's own Caruna+ account and collected historical consumption only. Credentials were entered through a local hidden prompt and stored temporarily in a mode-600 environment file outside the repository. The wrapper deleted that file after each run. Raw response bodies, HAR files, cookies, and tokens were not saved.

### Recorded deviation

During the earlier manual browser investigation, the portal issued:

`PUT /api/customers/update-campaign-seen`

This was outside the plan's read-only constraint and appeared to be triggered by portal navigation rather than an intentional API call by the agent. The user explicitly accepted this deviation. The successful pycaruna run contained no PUT, PATCH, or DELETE requests; its only non-GET requests were the four authentication POSTs listed below.

## 2. Client and environment

- Repository: https://github.com/kimmolinna/pycaruna
- Commit: `65f859c28cba8cf47b17b5676007440813e64d9f`
- Commit date: 2026-10-10T09:48:30Z
- Python: 3.9.6
- requests: 2.32.5
- beautifulsoup4: 4.15.0
- lxml: 6.2.1
- urllib3: 2.6.3
- Environment: disposable virtual environment outside the repository

Python emitted a `NotOpenSSLWarning` because the system SSL module uses LibreSSL 2.8.3. Setup, synthetic tests, authentication, and both data GETs nevertheless completed successfully.

The newer kimmolinna variant was selected instead of Jalle19/pycaruna commit `92fe07c4a3f4b52e7633b007af8e5d132a2941e3` (2025-02-17) because its current login flow matched the captured flow and it provides the required hourly/day query.

## 3. Authentication findings

Observed flow:

`POST /api/authorization/login` → OAuth2 authorize → Wicket username/password login → `POST /commonauth` → authorization code return → `POST /api/authorization/token` → Bearer-authenticated data GETs

The successful pycaruna request log contained 10 requests:

- Non-GET requests, all authentication-related:
  - `POST /api/authorization/login`
  - `POST /portal/login`
  - `POST /commonauth`
  - `POST /api/authorization/token`
- Data GETs:
  - `GET /api/customers/[customer]/assets`
  - `GET /api/customers/[customer]/assets/[asset]/energy?year=2026&month=12&day=29&timespan=daily`

Login form field names included `ttqusername` and `userPassword`; values were not recorded. The token request contained `code`, `session_state`, and `state`; values were redacted.

Token response fields were `token`, `expiresAt`, `user`, and `redirectAfterLogin`. The token was opaque, not a JWT. A manual browser token exchange measured approximately 3299 seconds from issue to expiry. The successful pycaruna run recorded expiry at `2026-12-30T13:20:37+00:00`.

Additional observations:

- User type: individual
- Own customer count: 1
- Represented customer count: 0
- Bank-credential login: false
- No MFA or CAPTCHA step appeared in the captured flows.
- Terms acceptance was not separately verified.
- No token renewal request or refresh field was observed.
- A single dummy invalid-token GET returned HTTP 403 with a JSON `Message` field and no `WWW-Authenticate` header. This was an invalid-token probe, not a true expired-token test.

## 4. Metering-point discovery

`GET /api/customers/[customer]/assets` returned HTTP 200 with one asset. Relevant fields included `assetId`, `customerId`, `gsrn`, `contractId`, `type`, and `contractType`. Observed type values were `consumptionMeteringPoint` and `energyTransferContract`. Identifiers and addresses were redacted.

The earlier browser capture also recorded `GET /api/customers/[customer]/assets/meteringpoints` with HTTP 200 and one metering point. Fields included `gsrn`, `meteringPointNumber`, `meteringTimeStep`, and a numeric type code whose mapping was not verified.

The customer identifier was consistent across the captured API URLs, and the energy asset identifier matched a discovery identifier. Only one point was observed, so selection and aggregation behavior for multiple points remains unverified.

## 5. Consumption data

### Requests

Supplementary browser captures:

- `GET /api/customers/[customer]/assets/[asset]/energy?year=2026&month=12&timespan=monthly` → 200, 31 rows
- `GET /api/customers/[customer]/assets/[asset]/energy?year=2025&month=12&timespan=monthly` → 200, 31 rows
- Conditional repeats returned 304 with cache validators.

Final pycaruna hourly/day request:

- `GET /api/customers/[customer]/assets/[asset]/energy?year=2026&month=12&day=29&timespan=daily` → 200, 24 rows

### Response schema

Each hourly row contained:

- `timestamp`
- `totalConsumption`
- `invoicedConsumption`
- `statuses.totalConsumption`
- `statuses.invoicedConsumption`
- `distributionBaseFee`
- `distributionFee`
- `distributionFeeByTransferProductParts.general`
- `electricityTax`
- `invoicedConsumptionByTransferProductParts.general`
- `spotPrice`
- `temperature`
- `totalFee`
- `valueAddedTax`

### Portal comparison

The user compared these samples with Caruna+ and confirmed that the values and kWh unit match:

| Date | Interval | totalConsumption | invoicedConsumption | Status |
| --- | --- | ---: | ---: | ---: |
| 2026-12-29 | 00:00 +02:00 | 0.24 | 0.24 | 150 |
| 2026-12-29 | 01:00 +02:00 | 0.16 | 0.16 | 150 |
| 2026-12-29 | 21:00 +02:00 | 0.36 | 0.36 | 150 |
| 2026-12-29 | 22:00 +02:00 | 0.32 | 0.32 | 150 |
| 2026-12-29 | 23:00 +02:00 | 0.27 | 0.27 | 150 |

The user also confirmed that 2026-12-29 23:00 +02:00 was the latest available interval.

### Interval and quality observations

- 24 rows covering 00:00 through 23:00 on 2026-12-29
- Explicit `+02:00` offsets on every timestamp
- 23 intervals of 60 minutes
- No null consumption fields
- No negative or zero consumption values
- No duplicate raw timestamps or duplicate instants
- Minimum sampled value: 0.16
- Maximum sampled value: 1.7
- Every row had status 150 for both consumption fields
- The user saw no estimated or corrected readings in the portal for this day

The payload had no explicit unit field; the user confirmed kWh through the portal comparison. These are interval-energy values, not instantaneous power.

An independent public client, https://github.com/TimotheosOfLifeHill/Caruna-Plus-Client, treats status 150 as valid in `carunaplusservice/api_client.py`. This is useful reference evidence but not an official Caruna definition. Implementation must preserve the raw status rather than silently discarding or reclassifying rows.

### DST and anomaly coverage

The live target day had no DST transition. A synthetic test for 2026-10-25 correctly detected a duplicate instant across different UTC offsets. Live DST behavior was not tested. Jalle19/pycaruna's README historically documents duplicate DST datapoints and links issue #7; that report is reference material, not current verification.

## 6. Verification evidence

Temporary workspace:

`SP=/private/var/folders/rv/78w1jnxd1jd5y6nzgvg9h8w00000gn/T/opencode/caruna-pycaruna-spike`

| Check | Command | Exit | Evidence |
| --- | --- | ---: | --- |
| Commit and imports | `test "$(git -C "$SP/pycaruna" rev-parse HEAD)" = "65f859c28cba8cf47b17b5676007440813e64d9f"` and `PYTHONPATH="$SP/pycaruna" "$SP/.venv/bin/python" -c "import pycaruna, requests, bs4, lxml"` | 0 | `IMPORT_OK`; expected commit |
| Synthetic interval/DST tests | `PYTHONPATH="$SP/pycaruna" "$SP/.venv/bin/python" "$SP/test_run_spike.py"` | 0 | `SYNTHETIC_TESTS_OK`; null count 1, 60-minute deltas, DST duplicate detected |
| Mocked main-call test | `PYTHONPATH="$SP/pycaruna" "$SP/.venv/bin/python" "$SP/test_run_spike_main.py"` | 0 | `MOCK_MAIN_TEST_OK`; year 2026, month 12, day 29 |
| First live run | `"$SP/run_spike.sh"` | 1 | HTTP 400 because the runner initially passed `year=2026-12-29`; fixed to separate YYYY/MM/DD |
| Corrected live run | `"$SP/run_spike.sh"` | 0 | `PYCARUNA_RUN_EXIT=0`; 10 requests, 24 hourly rows |
| Invalid-token probe | `"$SP/.venv/bin/python" "$SP/probe_invalid_token.py"` | 0 | Expected HTTP 403; no raw body saved |
| Artifact validation | `jq empty "$SP/sanitized-result.json"` and `"$SP/verify_artifacts.sh"` | 0 | Valid JSON, request audit passed, cleanup passed, secret scan passed |

The initial setup wrapper returned 1 after installation because zsh treats `status` as read-only. The corrected setup verification returned 0; this wrapper issue did not affect the client or data.

Sanitized run-artifact SHA-256 before the user's portal confirmation:

`d2196a4dd09a4be9609d9514c4c74ca3f72b483fa3f26fb7b519b88391e93d78`

The run artifact intentionally retained `portalComparison: pending-user` at execution time. The subsequent user confirmations are recorded in this report rather than by altering that evidence artifact.

## 7. Phase 1 constraints

- Implement UI-based reauthentication; do not assume a refresh-token flow.
- Use stable asset/GSRN identifiers for unique IDs, never addresses or email addresses.
- Preserve null, estimated, corrected, and raw status values explicitly.
- Treat values as interval energy in kWh, not instantaneous kW or cumulative register readings.
- Handle Europe/Helsinki DST gaps and duplicate instants with dedicated tests.
- Key backfill by metering point and interval start for idempotency.
- Use low-frequency polling and targeted retry after the normal daily update window.
- Never log credentials, tokens, cookies, sensitive identifiers, or raw payloads.
- Do not add account or data mutations.
- Do not claim multiple-point, live-DST, or true expired-token compatibility until separately verified.
