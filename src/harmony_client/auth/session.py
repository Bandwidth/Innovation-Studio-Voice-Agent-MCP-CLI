"""Profile-bound opaque access tokens and OIDC login identity."""

from dataclasses import dataclass, field
from datetime import datetime
from typing import Protocol

from harmony_client.config import Profile


@dataclass(frozen=True, slots=True)
class Principal:
    """Identity obtained from the validated OIDC ID token."""

    subject: str


@dataclass(frozen=True, slots=True)
class Session[PrincipalT]:
    """Opaque bearer credential with expiry supplied by the token endpoint."""

    profile: Profile
    access_token: str = field(repr=False)
    principal: PrincipalT = field(repr=False)
    expires_at: datetime

    def __post_init__(self) -> None:
        if (
            not isinstance(self.access_token, str)
            or not self.access_token
            or any(ord(char) < 33 or ord(char) > 126 for char in self.access_token)
        ):
            raise ValueError("A session requires a valid bearer credential.")
        if self.expires_at.tzinfo is None or self.expires_at.utcoffset() is None:
            raise ValueError("Session expiry must include a timezone.")


class SessionProvider[PrincipalT](Protocol):
    """Supply a current profile-bound session without launching a browser."""

    async def get_session(self, profile: Profile) -> Session[PrincipalT]: ...


type UserSession = Session[Principal]
type UserSessionProvider = SessionProvider[Principal]
