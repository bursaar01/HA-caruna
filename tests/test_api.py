"""Contract tests for the Caruna+ client against sanitized fixtures."""

import asyncio
import json
from datetime import UTC, date, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from zoneinfo import ZoneInfo

import aiohttp
import pytest
from pytest_homeassistant_custom_component.test_util.aiohttp import (
    AiohttpClientMockResponse,
)

from custom_components.caruna_plus.api import (
    CarunaPlusAuthError,
    CarunaPlusClient,
    CarunaPlusConnectionError,
    CarunaPlusResponseError,
)

FIXTURES = Path(__file__).parent / "fixtures"

API_BASE = "https://plus.caruna.fi"
AUTH_BASE = "https://authentication2.caruna.fi"
PORTAL_BASE = f"{AUTH_BASE}/portal"

LOGIN_URL = f"{API_BASE}/api/authorization/login"
AUTHORIZE_URL = f"{AUTH_BASE}/oauth2/authorize?client_id=test-client&state=test-state"
LOGIN_PAGE_URL = f"{PORTAL_BASE}/ngpostResponder?req=test-req-1"
WICKET_POST_URL = f"{PORTAL_BASE}/login?2-1.0-userIDPanel-usernameLogin-loginWithUserID"
AFTER_LOGIN_URL = f"{PORTAL_BASE}/wicket/bookmarkable/test.Page?4-test-redirect"
CONTINUE_URL = f"{PORTAL_BASE}/ngpostResponder?req=test-req-2"
COMMONAUTH_URL = f"{AUTH_BASE}/commonauth?sessionDataKey=test-session-data-key"
OPENID_RETURN_URL = (
    f"{API_BASE}/openid-login-return"
    "?code=test-code&session_state=test-session-state&state=test-state"
)
TOKEN_URL = f"{API_BASE}/api/authorization/token"
ASSETS_URL = f"{API_BASE}/api/customers/test-customer-1/assets"
ENERGY_URL = f"{API_BASE}/api/customers/test-customer-1/assets/test-asset-1/energy"

USERNAME = "test-user"
PASSWORD = "test-password"
ASSET_ID = "test-asset-1"


def _fixture(name: str) -> str:
    """Read a sanitized fixture file."""
    return (FIXTURES / name).read_text(encoding="utf-8")


def _fixture_json(name: str) -> object:
    """Read a sanitized JSON fixture file."""
    return json.loads(_fixture(name))


def _mock_login_flow(
    mock, *, wicket_response: str | None = None, token_payload: object | None = None
) -> None:
    """Register the observed login flow with sanitized fixtures."""
    mock.post(LOGIN_URL, json={"loginRedirectUrl": AUTHORIZE_URL})
    mock.get(AUTHORIZE_URL, text=_fixture("authorize.html"))
    mock.get(LOGIN_PAGE_URL, text=_fixture("login_page.html"))
    mock.post(
        WICKET_POST_URL,
        text=(
            wicket_response
            if wicket_response is not None
            else _fixture("wicket_ajax.xml")
        ),
    )
    mock.get(AFTER_LOGIN_URL, text=_fixture("post_login.html"))
    mock.get(CONTINUE_URL, text=_fixture("continue_page.html"))
    mock.post(
        COMMONAUTH_URL,
        status=302,
        headers={"Location": OPENID_RETURN_URL},
        text="",
    )
    mock.get(OPENID_RETURN_URL, text="")
    mock.post(
        TOKEN_URL,
        json=(
            token_payload if token_payload is not None else _fixture_json("token.json")
        ),
    )


def _login_post_count(mock) -> int:
    """Count authorization login POSTs in the recorded calls."""
    return sum(
        1
        for method, url, _, _ in mock.mock_calls
        if method.lower() == "post" and str(url).split("?")[0] == LOGIN_URL
    )


def _call_for(mock, path: str):
    """Return the first recorded call for a URL path."""
    return next(call for call in mock.mock_calls if str(call[1]).split("?")[0] == path)


@pytest.fixture
async def client(aioclient_mock):
    """Client bound to the mocked aiohttp session."""
    session = aioclient_mock.create_session(asyncio.get_running_loop())
    client = CarunaPlusClient(USERNAME, PASSWORD, session=session)
    yield client
    await client.async_close()
    await session.close()


async def test_validate_account_discovers_consumption_points(
    client, aioclient_mock
) -> None:
    """Login plus discovery returns only consumption metering points."""
    _mock_login_flow(aioclient_mock)
    aioclient_mock.get(ASSETS_URL, json=_fixture_json("assets.json"))

    account = await client.async_validate_account()

    assert account.customer_id == "test-customer-1"
    assert len(account.metering_points) == 1
    point = account.metering_points[0]
    assert point.gsrn == "10000000000000000001"
    assert point.asset_id == ASSET_ID
    assert point.customer_id == "test-customer-1"

    assets_call = _call_for(aioclient_mock, ASSETS_URL)
    assert assets_call[3]["Authorization"] == "Bearer test-opaque-token"

    token_call = _call_for(aioclient_mock, TOKEN_URL)
    assert token_call[2] == {
        "code": "test-code",
        "session_state": "test-session-state",
        "state": "test-state",
    }


async def test_validate_account_invalid_credentials(client, aioclient_mock) -> None:
    """A credential submit without a Wicket redirect raises auth error."""
    _mock_login_flow(aioclient_mock, wicket_response=_fixture("login_page.html"))

    with pytest.raises(CarunaPlusAuthError) as err:
        await client.async_validate_account()

    assert USERNAME not in str(err.value)
    assert PASSWORD not in str(err.value)


@pytest.mark.parametrize(
    "redirect",
    [
        "/portal/wicket/bookmarkable/test.Page?4-test-redirect",
        f"{PORTAL_BASE}/wicket/bookmarkable/test.Page?4-test-redirect",
    ],
)
async def test_validate_account_resolves_wicket_redirect_shapes(
    client, aioclient_mock, redirect
) -> None:
    """Root-relative and absolute Wicket redirects reach the same page."""
    _mock_login_flow(
        aioclient_mock,
        wicket_response=f"<redirect><![CDATA[{redirect}]]></redirect>",
    )
    aioclient_mock.get(ASSETS_URL, json=_fixture_json("assets.json"))

    account = await client.async_validate_account()

    assert account.customer_id == "test-customer-1"


@pytest.mark.parametrize("expires_at", [4_070_908_800, 4_070_908_800_000])
async def test_validate_account_accepts_numeric_token_expiry(
    client, aioclient_mock, expires_at
) -> None:
    """Epoch seconds and milliseconds both produce the same expiry."""
    token_payload = json.loads(_fixture("token.json"))
    token_payload["expiresAt"] = expires_at
    _mock_login_flow(aioclient_mock, token_payload=token_payload)
    aioclient_mock.get(ASSETS_URL, json=_fixture_json("assets.json"))

    account = await client.async_validate_account()

    assert account.customer_id == "test-customer-1"
    assert client._token_expires == datetime(2099, 1, 1, tzinfo=UTC)


async def test_token_cached_between_calls(client, aioclient_mock) -> None:
    """A valid token is reused; no second login happens."""
    _mock_login_flow(aioclient_mock)
    aioclient_mock.get(ASSETS_URL, json=_fixture_json("assets.json"))
    aioclient_mock.get(ENERGY_URL, json=_fixture_json("energy_daily.json"))

    await client.async_validate_account()
    await client.async_get_daily_energy(ASSET_ID, date(2026, 12, 29))

    assert _login_post_count(aioclient_mock) == 1


async def test_expired_token_triggers_relogin(client, aioclient_mock, freezer) -> None:
    """An expired token causes a silent re-login with stored credentials."""
    freezer.move_to(datetime(2098, 12, 31, 23, 0, tzinfo=UTC))
    _mock_login_flow(aioclient_mock)
    aioclient_mock.get(ASSETS_URL, json=_fixture_json("assets.json"))
    aioclient_mock.get(ENERGY_URL, json=_fixture_json("energy_daily.json"))

    await client.async_validate_account()
    assert _login_post_count(aioclient_mock) == 1

    freezer.move_to(datetime(2099, 1, 1, 0, 2, tzinfo=UTC))
    await client.async_get_daily_energy(ASSET_ID, date(2026, 12, 29))

    assert _login_post_count(aioclient_mock) == 2


async def test_daily_energy_normalization(client, aioclient_mock) -> None:
    """Daily rows normalize timestamps, values, nulls and raw statuses."""
    _mock_login_flow(aioclient_mock)
    aioclient_mock.get(ENERGY_URL, json=_fixture_json("energy_daily.json"))

    intervals = await client.async_get_daily_energy(ASSET_ID, date(2026, 12, 29))

    assert len(intervals) == 3
    first, second, third = intervals
    assert first.timestamp == datetime(
        2026, 12, 29, 0, 0, tzinfo=timezone(timedelta(hours=2))
    )
    assert first.total_consumption == 1.5
    assert first.invoiced_consumption == 1.5
    assert first.total_status == 150
    assert first.invoiced_status == 150
    # Nulls are preserved, never converted to zero.
    assert second.total_consumption is None
    assert second.invoiced_consumption is None
    assert second.total_status == 150
    # Raw statuses are preserved even when fields differ.
    assert third.total_status == 100
    assert third.invoiced_status == 150
    assert third.total_consumption == 0.25
    assert third.invoiced_consumption == 0.5

    energy_call = _call_for(aioclient_mock, ENERGY_URL)
    query = parse_qs(urlsplit(str(energy_call[1])).query)
    assert query == {
        "year": ["2026"],
        "month": ["12"],
        "day": ["29"],
        "timespan": ["daily"],
    }
    assert energy_call[3]["Authorization"] == "Bearer test-opaque-token"


async def test_monthly_energy_query(client, aioclient_mock) -> None:
    """Monthly queries use timespan=monthly without a day parameter."""
    _mock_login_flow(aioclient_mock)
    aioclient_mock.get(ENERGY_URL, json=_fixture_json("energy_monthly.json"))

    intervals = await client.async_get_monthly_energy(ASSET_ID, 2026, 12)

    assert len(intervals) == 2
    assert intervals[0].total_consumption == 12.5
    energy_call = _call_for(aioclient_mock, ENERGY_URL)
    query = parse_qs(urlsplit(str(energy_call[1])).query)
    assert query == {
        "year": ["2026"],
        "month": ["12"],
        "timespan": ["monthly"],
    }


async def test_token_rejected_once_relogs_in_and_retries(
    client, aioclient_mock
) -> None:
    """A single 403 causes one re-login and a successful retry."""
    _mock_login_flow(aioclient_mock)
    responses = [
        {"status": 403, "json": {"Message": "token rejected"}},
        {"status": 200, "json": _fixture_json("energy_daily.json")},
    ]

    async def _energy_responses(method, url, data):
        return AiohttpClientMockResponse(method=method, url=url, **responses.pop(0))

    aioclient_mock.get(ENERGY_URL, side_effect=_energy_responses)

    intervals = await client.async_get_daily_energy(ASSET_ID, date(2026, 12, 29))

    assert len(intervals) == 3
    assert _login_post_count(aioclient_mock) == 2


async def test_token_persistent_rejection_raises_auth_error(
    client, aioclient_mock
) -> None:
    """A repeated 403 after re-login raises an auth error."""
    _mock_login_flow(aioclient_mock)
    aioclient_mock.get(ENERGY_URL, status=403, json={"Message": "rejected"})

    with pytest.raises(CarunaPlusAuthError):
        await client.async_get_daily_energy(ASSET_ID, date(2026, 12, 29))

    assert _login_post_count(aioclient_mock) == 2


async def test_connection_error_is_sanitized(client, aioclient_mock) -> None:
    """Network failures map to a connection error without leaking."""
    _mock_login_flow(aioclient_mock)
    aioclient_mock.get(ENERGY_URL, exc=aiohttp.ClientConnectionError("boom"))

    with pytest.raises(CarunaPlusConnectionError) as err:
        await client.async_get_daily_energy(ASSET_ID, date(2026, 12, 29))

    message = str(err.value)
    assert "test-customer-1" not in message
    assert ASSET_ID not in message
    assert "test-opaque-token" not in message
    assert USERNAME not in message
    assert PASSWORD not in message


async def test_malformed_energy_payload_raises_response_error(
    client, aioclient_mock
) -> None:
    """A non-list energy payload raises a sanitized response error."""
    _mock_login_flow(aioclient_mock)
    aioclient_mock.get(ENERGY_URL, json={"unexpected": "shape"})

    with pytest.raises(CarunaPlusResponseError) as err:
        await client.async_get_daily_energy(ASSET_ID, date(2026, 12, 29))

    assert "test-customer-1" not in str(err.value)


async def test_naive_timestamp_is_localized_to_helsinki(client, aioclient_mock) -> None:
    """Naive timestamps localize to Europe/Helsinki, never to UTC."""
    _mock_login_flow(aioclient_mock)
    aioclient_mock.get(
        ENERGY_URL,
        json=[
            {
                "timestamp": "2026-12-29T00:00:00",
                "totalConsumption": 1.0,
                "invoicedConsumption": 1.0,
                "statuses": {
                    "totalConsumption": 150,
                    "invoicedConsumption": 150,
                },
            }
        ],
    )

    intervals = await client.async_get_daily_energy(ASSET_ID, date(2026, 12, 29))

    assert intervals[0].timestamp.tzinfo == ZoneInfo("Europe/Helsinki")
    assert intervals[0].timestamp.utcoffset() == timedelta(hours=2)


async def test_requests_are_read_only(client, aioclient_mock) -> None:
    """Only auth POSTs and data GETs are issued; no mutations ever."""
    _mock_login_flow(aioclient_mock)
    aioclient_mock.get(ASSETS_URL, json=_fixture_json("assets.json"))
    aioclient_mock.get(ENERGY_URL, json=_fixture_json("energy_daily.json"))

    await client.async_validate_account()
    await client.async_get_daily_energy(ASSET_ID, date(2026, 12, 29))

    allowed_post_paths = {
        f"{API_BASE}/api/authorization/login",
        f"{PORTAL_BASE}/login",
        f"{AUTH_BASE}/commonauth",
        f"{API_BASE}/api/authorization/token",
    }
    assert aioclient_mock.mock_calls
    for method, url, _, _ in aioclient_mock.mock_calls:
        method = method.lower()
        path = str(url).split("?")[0]
        if method == "get":
            continue
        assert method == "post"
        assert path in allowed_post_paths
        assert "update-campaign-seen" not in str(url)
