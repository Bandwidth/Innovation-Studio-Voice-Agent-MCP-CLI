"""Session acquisition contract shared by the future HTTP and auth adapters."""

from dataclasses import dataclass, field
from datetime import datetime
from typing import Protocol

from harmony_client.config import Profile


@dataclass(frozen=True, slots=True)
class VerifiedSession[PrincipalT]:
    """A profile-bound access token with a principal verified by Labs auth.

    PrincipalT will be labs_auth.Principal in the auth implementation. The
    generic avoids importing that SDK before the Phase 3 integration. This
    container performs no authentication and must never be built from raw,
    unverified claims. Tokens/principals are excluded from representations.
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
