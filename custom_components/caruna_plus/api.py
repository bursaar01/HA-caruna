"""Async client for the unofficial Caruna+ API.

The flow implemented here mirrors the sequence verified in the phase 0
spike (SPIKE.md sections 3 to 5) and the reference client it used:
authorization login POST, OAuth2 authorize page, Wicket credential form,
commonauth form post with a redirect to the openid return URL, and the
token exchange POST, followed by read-only data GETs.

Design constraints from the plan and the spike:

- Read-only: only the authentication requests above and data GETs are
  issued. No account or data mutations, ever.
- Redaction: error messages name the failing step and HTTP status only.
  URLs, credentials, tokens, cookies, customer and asset identifiers,
  and payload fragments never appear in errors or logs.
- Token handling: the token is opaque with an observed lifetime of
  about 55 minutes and no refresh flow. The client re-logs in with the
  stored credentials when the token expires; UI reauthentication is the
  fallback when that login fails (CarunaPlusAuthError).
- The client is independent of Home Assistant: it takes an optional
  aiohttp session and otherwise owns its own, because the login flow is
  cookie-based across three hosts.

Live compatibility is not claimed here: contract tests run against
sanitized fixtures, and the live read-only smoke test is phase 5 scope.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from html.parser import HTMLParser
from typing import Any
from urllib.parse import parse_qsl, urljoin, urlsplit
from zoneinfo import ZoneInfo

import aiohttp

API_BASE = "https://plus.caruna.fi"
AUTH_BASE = "https://authentication2.caruna.fi"
PORTAL_BASE = f"{AUTH_BASE}/portal"
HELSINKI = ZoneInfo("Europe/Helsinki")

_LOGIN_COMPONENT = "0-userIDPanel-usernameLogin-loginWithUserID"
_WICKET_HEADERS = {
    "Wicket-Ajax": "true",
    "Wicket-Ajax-BaseURL": ".",
    "Wicket-FocusedElementId": "loginWithUserID5",
    "X-Requested-With": "XMLHttpRequest",
    "Origin": AUTH_BASE,
    "Referer": f"{PORTAL_BASE}/",
}
_META_REFRESH_RE = re.compile(r"^\s*\d+\s*;\s*url\s*=\s*(.+)$", re.IGNORECASE)
_MAX_REDIRECT_HOPS = 10
_TOKEN_EXPIRY_MARGIN = timedelta(seconds=60)
_REQUEST_TIMEOUT = aiohttp.ClientTimeout(total=30)


class CarunaPlusError(Exception):
    """Base error for Caruna+ client failures."""


class CarunaPlusAuthError(CarunaPlusError):
    """Credentials were rejected or the token is no longer valid."""


class CarunaPlusConnectionError(CarunaPlusError):
    """The Caruna+ service could not be reached."""


class CarunaPlusResponseError(CarunaPlusError):
    """The Caruna+ service returned an unexpected or unreadable response."""


@dataclass(frozen=True)
class MeteringPoint:
    """A consumption metering point discovered on the account.

    Identifiers are stable Caruna+ asset and GSRN values, never derived
    from addresses or email addresses.
    """

    gsrn: str
    asset_id: str
    customer_id: str


@dataclass(frozen=True)
class Account:
    """A validated Caruna+ account and its metering points."""

    customer_id: str
    metering_points: tuple[MeteringPoint, ...]


@dataclass(frozen=True)
class EnergyInterval:
    """One consumption interval; values are interval energy in kWh.

    Null consumption and raw status codes are preserved as observed;
    status semantics are not reclassified (SPIKE.md section 5).
    """

    timestamp: datetime
    total_consumption: float | None
    invoiced_consumption: float | None
    total_status: int | None
    invoiced_status: int | None


class _PageParser(HTMLParser):
    """Collect the form and meta elements the login flow depends on."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.form_actions: list[str] = []
        self.hidden_fields: dict[str, str] = {}
        self.submit_names: list[str] = []
        self.meta_refreshes: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = {name: value or "" for name, value in attrs}
        if tag == "form":
            action = attributes.get("action")
            if action:
                self.form_actions.append(action)
        elif tag == "input":
            input_type = attributes.get("type", "").lower()
            name = attributes.get("name")
            if not name:
                return
            if input_type == "hidden":
                self.hidden_fields[name] = attributes.get("value", "")
            elif input_type == "submit":
                self.submit_names.append(name)
        elif tag == "meta":
            match = _META_REFRESH_RE.match(attributes.get("content", ""))
            if match:
                self.meta_refreshes.append(match.group(1).strip())

    def meta_refresh(self, step: str) -> str:
        """Return the first meta refresh target."""
        if not self.meta_refreshes:
            raise CarunaPlusResponseError(
                f"Caruna+ login flow failed at {step}: no meta redirect"
            )
        return self.meta_refreshes[0]

    def first_form_action(self, step: str) -> str:
        """Return the first form action."""
        if not self.form_actions:
            raise CarunaPlusResponseError(
                f"Caruna+ login flow failed at {step}: no form found"
            )
        return self.form_actions[0]

    def first_submit_name(self, step: str) -> str:
        """Return the first submit button name."""
        if not self.submit_names:
            raise CarunaPlusResponseError(
                f"Caruna+ login flow failed at {step}: no submit button"
            )
        return self.submit_names[0]


def _wicket_redirect(text: str) -> str:
    """Read the URL from a Wicket AJAX CDATA redirect.

    A missing redirect after the credential submit means the login did
    not complete, which is how rejected credentials present themselves.
    """
    marker = "CDATA["
    start = text.find(marker)
    if start < 0:
        raise CarunaPlusAuthError(
            "Caruna+ login did not complete after credentials were submitted"
        )
    redirect = text[start + len(marker) :]
    end = redirect.find("]")
    if end < 0:
        raise CarunaPlusAuthError("Caruna+ login returned an incomplete redirect")
    return redirect[:end].strip()


def _parse_timestamp(value: Any) -> datetime:
    """Parse an interval timestamp, keeping the original UTC offset.

    Observed timestamps carry explicit offsets such as +02:00. Naive
    timestamps are localized to Europe/Helsinki per the spike note;
    they are never assumed to be UTC.
    """
    if not isinstance(value, str):
        raise CarunaPlusResponseError("Caruna+ energy row had an invalid timestamp")
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        raise CarunaPlusResponseError(
            "Caruna+ energy row had an invalid timestamp"
        ) from None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=HELSINKI)
    return parsed


def _optional_float(value: Any, field: str) -> float | None:
    """Return a float or None, preserving nulls without using zero."""
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise CarunaPlusResponseError(f"Caruna+ energy row had an invalid {field}")
    return float(value)


def _optional_int(value: Any, field: str) -> int | None:
    """Return an int or None, preserving nulls and raw status codes."""
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise CarunaPlusResponseError(f"Caruna+ energy row had an invalid {field}")
    return value


def _normalize_interval(row: Any) -> EnergyInterval:
    """Normalize one energy row, preserving nulls and raw status codes."""
    if not isinstance(row, dict):
        raise CarunaPlusResponseError("Caruna+ energy row had an unexpected shape")
    if "timestamp" not in row:
        raise CarunaPlusResponseError("Caruna+ energy row was missing a timestamp")
    statuses = row.get("statuses")
    if not isinstance(statuses, dict):
        statuses = {}
    return EnergyInterval(
        timestamp=_parse_timestamp(row["timestamp"]),
        total_consumption=_optional_float(
            row.get("totalConsumption"), "totalConsumption"
        ),
        invoiced_consumption=_optional_float(
            row.get("invoicedConsumption"), "invoicedConsumption"
        ),
        total_status=_optional_int(
            statuses.get("totalConsumption"), "totalConsumption status"
        ),
        invoiced_status=_optional_int(
            statuses.get("invoicedConsumption"), "invoicedConsumption status"
        ),
    )


class CarunaPlusClient:
    """Async Caruna+ client; see the module docstring for constraints."""

    def __init__(
        self,
        username: str,
        password: str,
        session: aiohttp.ClientSession | None = None,
    ) -> None:
        """Store credentials; never log them.

        An injected session is never closed by the client; without one
        the client creates and owns its session lazily.
        """
        self._username = username
        self._password = password
        self._session = session
        self._owns_session = session is None
        self._token: str | None = None
        self._token_expires: datetime | None = None
        self._customer_id: str | None = None

    async def async_close(self) -> None:
        """Close the owned session, if any, and drop cached auth state."""
        if self._owns_session and self._session is not None:
            await self._session.close()
        self._session = None
        self._clear_auth()

    def _clear_auth(self) -> None:
        self._token = None
        self._token_expires = None
        self._customer_id = None

    async def _get_session(self) -> aiohttp.ClientSession:
        if self._session is None:
            self._session = aiohttp.ClientSession(timeout=_REQUEST_TIMEOUT)
            self._owns_session = True
        return self._session

    # Public API

    async def async_validate_account(self) -> Account:
        """Log in and discover the account metering points."""
        await self._async_login()
        points = await self.async_get_metering_points()
        if self._customer_id is None:
            raise CarunaPlusResponseError("Caruna+ login returned no customer")
        return Account(customer_id=self._customer_id, metering_points=points)

    async def async_get_metering_points(self) -> tuple[MeteringPoint, ...]:
        """Discover consumption metering points on the account."""
        await self._async_ensure_login()
        if self._customer_id is None:
            raise CarunaPlusResponseError("Caruna+ login returned no customer")
        payload = await self._async_get_json(
            f"{API_BASE}/api/customers/{self._customer_id}/assets"
        )
        if not isinstance(payload, list):
            raise CarunaPlusResponseError(
                "Caruna+ asset discovery returned an unexpected shape"
            )
        points: list[MeteringPoint] = []
        for asset in payload:
            if (
                not isinstance(asset, dict)
                or asset.get("type") != "consumptionMeteringPoint"
            ):
                continue
            if "gsrn" not in asset or "assetId" not in asset:
                raise CarunaPlusResponseError(
                    "Caruna+ asset discovery returned an incomplete metering point"
                )
            points.append(
                MeteringPoint(
                    gsrn=str(asset["gsrn"]),
                    asset_id=str(asset["assetId"]),
                    customer_id=str(asset.get("customerId") or self._customer_id),
                )
            )
        return tuple(points)

    async def async_get_daily_energy(
        self, asset_id: str, day: date
    ) -> tuple[EnergyInterval, ...]:
        """Return hourly interval energy in kWh for one day."""
        return await self._async_get_energy(
            asset_id,
            {
                "year": f"{day.year:04d}",
                "month": f"{day.month:02d}",
                "day": f"{day.day:02d}",
                "timespan": "daily",
            },
        )

    async def async_get_monthly_energy(
        self, asset_id: str, year: int, month: int
    ) -> tuple[EnergyInterval, ...]:
        """Return daily interval energy in kWh for one month."""
        return await self._async_get_energy(
            asset_id,
            {"year": f"{year:04d}", "month": f"{month:02d}", "timespan": "monthly"},
        )

    # Data requests

    async def _async_get_energy(
        self, asset_id: str, params: dict[str, str]
    ) -> tuple[EnergyInterval, ...]:
        await self._async_ensure_login()
        if self._customer_id is None:
            raise CarunaPlusResponseError("Caruna+ login returned no customer")
        url = f"{API_BASE}/api/customers/{self._customer_id}/assets/{asset_id}/energy"
        payload = await self._async_get_json(url, params=params)
        if not isinstance(payload, list):
            raise CarunaPlusResponseError(
                "Caruna+ energy query returned an unexpected shape"
            )
        return tuple(_normalize_interval(row) for row in payload)

    async def _async_get_json(
        self,
        url: str,
        *,
        params: dict[str, str] | None = None,
        _retry_auth: bool = True,
    ) -> Any:
        """GET a JSON resource with one re-login retry on token rejection."""
        if self._token is None:
            await self._async_login()
        status, text, _ = await self._async_request(
            "get",
            url,
            step="data request",
            params=params,
            headers=self._auth_headers(),
        )
        if status == 403:
            self._clear_auth()
            if _retry_auth:
                await self._async_login()
                return await self._async_get_json(url, params=params, _retry_auth=False)
            raise CarunaPlusAuthError("Caruna+ rejected the access token")
        if status >= 500:
            raise CarunaPlusConnectionError(f"Caruna+ service error (HTTP {status})")
        if status != 200:
            raise CarunaPlusResponseError(
                f"Caruna+ data request failed (HTTP {status})"
            )
        return self._parse_json(text, step="data request")

    def _auth_headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self._token}"}

    # Login flow

    async def _async_ensure_login(self) -> None:
        if self._token is None or self._token_expired():
            await self._async_login()

    def _token_expired(self) -> bool:
        if self._token_expires is None:
            return True
        return datetime.now(UTC) >= self._token_expires - _TOKEN_EXPIRY_MARGIN

    async def _async_login(self) -> None:
        """Run the observed login flow; cache token, expiry and customer."""
        self._clear_auth()

        # 1. Start the authorization flow.
        status, text, _ = await self._async_request(
            "post",
            f"{API_BASE}/api/authorization/login",
            step="authorization login",
            json={"redirectAfterLogin": f"{API_BASE}/", "language": "fi"},
        )
        if status != 200:
            raise CarunaPlusResponseError(
                f"Caruna+ login flow failed at authorization login (HTTP {status})"
            )
        payload = self._parse_json(text, step="authorization login")
        authorize_url = (
            payload.get("loginRedirectUrl") if isinstance(payload, dict) else None
        )
        if not isinstance(authorize_url, str) or not authorize_url:
            raise CarunaPlusResponseError(
                "Caruna+ login flow failed at authorization login: no redirect URL"
            )

        # 2. The authorize page meta-refreshes to the Wicket login page.
        status, text, _ = await self._async_request(
            "get", authorize_url, step="authorize page"
        )
        if status != 200:
            raise CarunaPlusResponseError(
                f"Caruna+ login flow failed at authorize page (HTTP {status})"
            )
        parser = _PageParser()
        parser.feed(text)
        login_page_url = urljoin(authorize_url, parser.meta_refresh("authorize page"))

        # 3. Read the Wicket credential form.
        status, text, _ = await self._async_request(
            "get", login_page_url, step="credential form"
        )
        if status != 200:
            raise CarunaPlusResponseError(
                f"Caruna+ login flow failed at credential form (HTTP {status})"
            )
        parser = _PageParser()
        parser.feed(text)
        form_action = parser.first_form_action("credential form")
        submit_name = parser.first_submit_name("credential form")
        # Mirror the reference client Wicket handling: drop the leading
        # character, keep the 11-character page prefix, and target the
        # username login component.
        action = form_action[1:][:11] + _LOGIN_COMPONENT
        fields = dict(parser.hidden_fields)
        fields["ttqusername"] = self._username
        fields["userPassword"] = self._password
        fields[submit_name] = "1"

        # 4. Submit credentials through the Wicket AJAX endpoint.
        credential_url = PORTAL_BASE + action
        status, text, _ = await self._async_request(
            "post",
            credential_url,
            step="credential submit",
            data=fields,
            headers=_WICKET_HEADERS,
        )
        if status != 200:
            raise CarunaPlusResponseError(
                f"Caruna+ login flow failed at credential submit (HTTP {status})"
            )
        after_login_url = urljoin(credential_url, _wicket_redirect(text))

        # 5. The post-login page meta-refreshes to the continue page.
        status, text, _ = await self._async_request(
            "get", after_login_url, step="post-login page"
        )
        if status != 200:
            raise CarunaPlusResponseError(
                f"Caruna+ login flow failed at post-login page (HTTP {status})"
            )
        parser = _PageParser()
        parser.feed(text)
        continue_url = urljoin(after_login_url, parser.meta_refresh("post-login page"))

        # 6. The continue page form posts to commonauth.
        status, text, _ = await self._async_request(
            "get", continue_url, step="token form"
        )
        if status != 200:
            raise CarunaPlusResponseError(
                f"Caruna+ login flow failed at token form (HTTP {status})"
            )
        parser = _PageParser()
        parser.feed(text)
        commonauth_url = urljoin(continue_url, parser.first_form_action("token form"))

        # 7. Post the form and follow redirect hops to the return URL.
        return_url = await self._async_post_following_redirects(
            commonauth_url, dict(parser.hidden_fields), step="token exchange"
        )
        query = urlsplit(return_url).query
        if not query:
            raise CarunaPlusResponseError(
                "Caruna+ login flow failed at token exchange: no code query"
            )
        token_fields = dict(parse_qsl(query))

        # 8. Exchange the code for the opaque token.
        status, text, _ = await self._async_request(
            "post",
            f"{API_BASE}/api/authorization/token",
            step="token exchange",
            data=token_fields,
        )
        if status != 200:
            raise CarunaPlusAuthError(f"Caruna+ token exchange failed (HTTP {status})")
        self._store_token(self._parse_json(text, step="token exchange"))

    def _store_token(self, payload: Any) -> None:
        """Validate and cache the token response fields."""
        if not isinstance(payload, dict):
            raise CarunaPlusResponseError(
                "Caruna+ token exchange returned an unexpected shape"
            )
        token = payload.get("token")
        expires = payload.get("expiresAt")
        user = payload.get("user")
        if not isinstance(token, str) or not token:
            raise CarunaPlusResponseError("Caruna+ token exchange returned no token")
        if isinstance(expires, (int, float)) and not isinstance(expires, bool):
            expiry_ms = expires if expires > 100_000_000_000 else expires * 1000
            try:
                expires_at = datetime.fromtimestamp(expiry_ms / 1000, tz=UTC)
            except OverflowError, OSError, ValueError:
                raise CarunaPlusResponseError(
                    "Caruna+ token exchange returned an invalid expiry"
                ) from None
        elif isinstance(expires, str):
            try:
                expires_at = datetime.fromisoformat(expires)
            except ValueError:
                raise CarunaPlusResponseError(
                    "Caruna+ token exchange returned an invalid expiry"
                ) from None
        else:
            raise CarunaPlusResponseError("Caruna+ token exchange returned no expiry")
        if expires_at.tzinfo is None:
            raise CarunaPlusResponseError(
                "Caruna+ token exchange returned a naive expiry"
            )
        own_customers = (
            user.get("ownCustomerNumbers") if isinstance(user, dict) else None
        )
        if not isinstance(own_customers, list) or not own_customers:
            raise CarunaPlusResponseError("Caruna+ token exchange returned no customer")
        self._token = token
        self._token_expires = expires_at
        self._customer_id = str(own_customers[0])

    async def _async_post_following_redirects(
        self, url: str, fields: dict[str, str], *, step: str
    ) -> str:
        """POST a form, follow redirect hops manually, return final URL.

        The commonauth step answers with an HTTP redirect to the openid
        return URL whose query carries the authorization code. Hops are
        followed explicitly so the code query can be captured; method
        and body handling mirrors standard 301/302/303 versus 307/308
        semantics.
        """
        current_url = url
        method = "post"
        data: dict[str, str] | None = fields
        for _ in range(_MAX_REDIRECT_HOPS):
            status, _, headers = await self._async_request(
                method, current_url, step=step, data=data, allow_redirects=False
            )
            if status in (301, 302, 303, 307, 308):
                location = headers.get("Location")
                if not location:
                    raise CarunaPlusResponseError(
                        f"Caruna+ login flow failed at {step}: redirect without target"
                    )
                current_url = urljoin(current_url, location)
                if status in (301, 302, 303):
                    method = "get"
                    data = None
                continue
            if status != 200:
                raise CarunaPlusResponseError(
                    f"Caruna+ login flow failed at {step} (HTTP {status})"
                )
            return current_url
        raise CarunaPlusResponseError(
            f"Caruna+ login flow failed at {step}: too many redirects"
        )

    # HTTP plumbing

    async def _async_request(
        self, method: str, url: str, *, step: str, **kwargs: Any
    ) -> tuple[int, str, Any]:
        """Issue one request; return (status, body text, headers).

        Connection failures are wrapped in sanitized errors; original
        exception text can contain URLs with sensitive identifiers and
        is never propagated.
        """
        session = await self._get_session()
        try:
            async with session.request(method, url, **kwargs) as resp:
                text = await resp.text()
                return resp.status, text, resp.headers
        except TimeoutError, aiohttp.ClientError:
            raise CarunaPlusConnectionError(
                f"Could not reach Caruna+ during {step}"
            ) from None
        except UnicodeDecodeError:
            raise CarunaPlusResponseError(
                f"Caruna+ returned an unreadable response during {step}"
            ) from None

    @staticmethod
    def _parse_json(text: str, *, step: str) -> Any:
        """Parse a JSON body or raise a sanitized response error."""
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            raise CarunaPlusResponseError(
                f"Caruna+ returned an unreadable response during {step}"
            ) from None
