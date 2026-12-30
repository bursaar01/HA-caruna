"""Async client boundary for the unofficial Caruna+ API.

Phase 1 (scaffold) defines the interface that the config flow and tests
depend on. The concrete authentication, token cache, discovery and energy
query implementation is phase 2 scope; see PLAN.md section 6 and the
phase 1 constraints in SPIKE.md section 7.
"""

from __future__ import annotations

from dataclasses import dataclass


class CarunaPlusError(Exception):
    """Base error for Caruna+ client failures."""


class CarunaPlusAuthError(CarunaPlusError):
    """Credentials were rejected or the token is no longer valid."""


class CarunaPlusConnectionError(CarunaPlusError):
    """The Caruna+ service could not be reached."""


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


class CarunaPlusClient:
    """Async Caruna+ client.

    The network implementation lands in phase 2; keeping the boundary here
    lets the config flow and its tests be built and verified now.
    """

    def __init__(self, username: str, password: str) -> None:
        """Store credentials for later use; never log them."""
        self._username = username
        self._password = password

    async def async_validate_account(self) -> Account:
        """Log in and discover the metering points on the account.

        Raises CarunaPlusAuthError on rejected credentials or an expired
        token, and CarunaPlusConnectionError on network or service failures.
        """
        raise NotImplementedError(
            "CarunaPlusClient network implementation is phase 2 scope (PLAN.md section 6)"
        )
