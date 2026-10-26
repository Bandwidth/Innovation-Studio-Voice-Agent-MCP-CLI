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
    """A profile-bound access token with a principal verified by Labs auth.

    Application sessions use labs_auth.Principal through the UserSession alias.
    The generic also supports controlled transports in offline tests. This
    container performs no authentication: application sessions must come from
    AccessTokenVerifier, never raw claims. Credentials/principals are excluded
    from representations.
    """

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
    """Supply a current verified session or raise ClientError.

    The implementation owns secure storage and automatic refresh. A request
    for another profile must never reuse a session for a different profile.
    This method does not launch a browser; login is a separate explicit step.
    """

    async def get_session(self, profile: Profile) -> VerifiedSession[PrincipalT]: ...


type UserSession = VerifiedSession[Principal]
type UserSessionProvider = SessionProvider[Principal]


class AccessTokenVerifier:
    """Verify access tokens with the existing REST contract, once per profile.

    Keep one verifier per profile so the SDK reuses its discovery/JWKS caches.
    Construction does no network I/O. Verification may fetch public metadata;
    it never issues a token, opens a browser, or accepts an API key/M2M session.
    fetcher is the SDK's optional transport hook for controlled environments.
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
            # SDK/transport exception text can contain credentials or claims.
            # Fail closed without exposing it; caller cancellation propagates.
            raise ClientError(
                ErrorCode.AUTHENTICATION_UNAVAILABLE,
                "The user session could not be verified. Try again later.",
            ) from None
        expiry = principal.expires_at
        if expiry is None or expiry.tzinfo is None or expiry.utcoffset() is None:
            raise ClientError(ErrorCode.AUTHENTICATION_REQUIRED, "The user access token has no usable expiration.")
        # Expiry/clock-skew verification remains SDK-owned. The shared session
        # manager refreshes before expiry; token-response expires_in is not proof.
        return VerifiedSession(self._profile, access_token, principal, expiry)
