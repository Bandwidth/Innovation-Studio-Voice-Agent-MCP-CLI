"""Verified user identity, sessions, and the shared session acquisition contract."""

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal, Protocol

from labs_auth import AsyncFetcher as LabsAsyncFetcher
from labs_auth import (
    AuthenticationError,
    DiscoveryError,
    JWKSFetchError,
    LabsAuth,
    LabsAuthSettings,
)
from labs_auth import ConfigurationError as LabsConfigurationError
from labs_auth import FetchResponse as LabsFetchResponse

from harmony_client.config import Profile
from harmony_client.results import ClientError, ConfigurationError, ErrorCode


@dataclass(frozen=True, slots=True)
class Principal:
    """Identity and exact grants derived from a verified access token."""

    subject: str
    subject_type: Literal["user", "client"]
    client_id: str | None = None
    scopes: frozenset[str] = field(default_factory=frozenset)
    permissions: frozenset[str] = field(default_factory=frozenset)
    expires_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class FetchResponse:
    status: int
    json: object = field(repr=False)
    headers: Mapping[str, str]


class AsyncFetcher(Protocol):
    async def __call__(self, url: str, *, headers: Mapping[str, str], timeout: float) -> FetchResponse: ...


def _sdk_fetcher(fetcher: AsyncFetcher) -> LabsAsyncFetcher:
    async def fetch(url: str, *, headers: Mapping[str, str], timeout: float) -> LabsFetchResponse:
        response = await fetcher(url, headers=headers, timeout=timeout)
        return LabsFetchResponse(response.status, response.json, response.headers)

    return fetch


@dataclass(frozen=True, slots=True)
class VerifiedSession[PrincipalT]:
    """Profile-bound session; obtain production instances through AccessTokenVerifier."""

    profile: Profile
    access_token: str = field(repr=False)
    principal: PrincipalT = field(repr=False)
    expires_at: datetime

    def __post_init__(self) -> None:
        if not self.access_token:
            raise ValueError("A verified session requires an access token.")
        if self.expires_at.tzinfo is None or self.expires_at.utcoffset() is None:
            raise ValueError("Session expiry must include a timezone.")


class SessionProvider[PrincipalT](Protocol):
    """Supply a current profile-bound session without launching a browser."""

    async def get_session(self, profile: Profile) -> VerifiedSession[PrincipalT]: ...


type UserSession = VerifiedSession[Principal]
type UserSessionProvider = SessionProvider[Principal]


class AccessTokenVerifier:
    """Verify REST user access tokens with labs-auth.

    Reuse one instance per profile to retain the SDK's discovery/JWKS caches.
    """

    def __init__(self, profile: Profile, *, fetcher: AsyncFetcher | None = None) -> None:
        self._profile = profile
        try:
            self._auth = LabsAuth(
                LabsAuthSettings(
                    issuer=profile.issuer,
                    audience=profile.resource,
                    allowed_algorithms=("RS256",),
                    require_header_typ=True,
                    enable_api_keys=False,
                ),
                fetcher=_sdk_fetcher(fetcher) if fetcher is not None else None,
            )
        except LabsConfigurationError:
            raise ConfigurationError("The Harmony authentication profile is not valid for the auth service.") from None

    async def verify(self, access_token: str) -> UserSession:
        """Return a profile-bound, SDK-verified user principal and token expiry."""
        if (
            not isinstance(access_token, str)
            or not access_token
            or any(ord(char) < 33 or ord(char) > 126 for char in access_token)
        ):
            raise ClientError(ErrorCode.AUTHENTICATION_REQUIRED, "A valid Harmony user session is required.")
        try:
            principal = await self._auth.token_verifier.verify_token(access_token)
        except (DiscoveryError, JWKSFetchError):
            raise ClientError(
                ErrorCode.AUTHENTICATION_UNAVAILABLE,
                "Authentication metadata is unavailable. Try again when the auth service is reachable.",
            ) from None
        except AuthenticationError:
            raise ClientError(
                ErrorCode.AUTHENTICATION_REQUIRED,
                "A valid Harmony user access token is required. Sign in again to continue.",
            ) from None
        except LabsConfigurationError:
            raise ConfigurationError("The Harmony authentication profile is not valid for the auth service.") from None
        except Exception:
            # SDK exceptions may expose credentials or claims.
            raise ClientError(
                ErrorCode.AUTHENTICATION_UNAVAILABLE,
                "The user session could not be verified. Try again later.",
            ) from None
        if principal.subject_type != "user":
            raise ClientError(
                ErrorCode.AUTHENTICATION_REQUIRED,
                "A valid Harmony user access token is required. Sign in again to continue.",
            )
        expiry = principal.expires_at
        if expiry is None or expiry.tzinfo is None or expiry.utcoffset() is None:
            raise ClientError(ErrorCode.AUTHENTICATION_REQUIRED, "The user access token has no usable expiration.")
        # Trust SDK-verified expiry, not the token response's expires_in.
        identity = Principal(
            subject=principal.subject,
            subject_type=principal.subject_type,
            client_id=principal.client_id,
            scopes=frozenset(principal.scopes),
            permissions=frozenset(principal.permissions),
            expires_at=expiry,
        )
        return VerifiedSession(self._profile, access_token, identity, expiry)
