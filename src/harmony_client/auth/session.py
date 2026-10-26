"""Labs-verified user sessions and the shared session acquisition contract."""

from dataclasses import dataclass, field
from datetime import datetime
from typing import Protocol

from labs_auth import (
    AsyncFetcher,
    AuthenticationError,
    AuthorizationError,
    DiscoveryError,
    JWKSFetchError,
    LabsAuth,
    LabsAuthSettings,
    Principal,
)
from labs_auth import ConfigurationError as LabsConfigurationError
from labs_auth.resource_server import policy as labs_policy

from harmony_client.config import Profile
from harmony_client.results import ClientError, ConfigurationError, ErrorCode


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
                fetcher=fetcher,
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
            labs_policy.require_user(principal)
        except (DiscoveryError, JWKSFetchError):
            raise ClientError(
                ErrorCode.AUTHENTICATION_UNAVAILABLE,
                "Authentication metadata is unavailable. Try again when the auth service is reachable.",
            ) from None
        except (AuthenticationError, AuthorizationError):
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
        expiry = principal.expires_at
        if expiry is None or expiry.tzinfo is None or expiry.utcoffset() is None:
            raise ClientError(ErrorCode.AUTHENTICATION_REQUIRED, "The user access token has no usable expiration.")
        # Trust SDK-verified expiry, not the token response's expires_in.
        return VerifiedSession(self._profile, access_token, principal, expiry)
