"""One workstation session shared by CLI/MCP, with no implicit browser login."""

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Literal

from harmony_client.auth.oauth_client import LoginResult, OAuthClient
from harmony_client.auth.session import AccessTokenVerifier, UserSession
from harmony_client.auth.store import CredentialStore, StoredCredentials
from harmony_client.config import Profile
from harmony_client.results import ClientError, ConfigurationError, ErrorCode, JsonValue

_REFRESH_WINDOW = timedelta(seconds=60)


@dataclass(frozen=True, slots=True)
class SessionStatus:
    """Safe status output; metadata verification is not an online API check."""

    profile: str
    authenticated: bool
    subject: str | None = None
    expires_at: datetime | None = None
    permissions: tuple[str, ...] = ()

    def as_dict(self) -> dict[str, JsonValue]:
        return {
            "profile": self.profile,
            "authenticated": self.authenticated,
            "subject": self.subject,
            "expires_at": self.expires_at.isoformat() if self.expires_at is not None else None,
            "permissions": list(self.permissions),
        }


@dataclass(frozen=True, slots=True)
class LogoutResult:
    removed: bool
    revocation: Literal["not_attempted", "unsupported", "succeeded", "failed"]


class SessionManager:
    """Concrete UserSessionProvider bound to one exact environment profile.

    OS credentials are reread on every request so another process's login,
    refresh, or logout is observed. Only login() opens a browser. Credential I/O
    runs off the event loop; a short profile lock protects each transaction.
    Constructor/permission catalog inspection do no I/O.
    """

    def __init__(
        self,
        profile: Profile,
        *,
        store: CredentialStore | None = None,
        verifier: AccessTokenVerifier | None = None,
        oauth_client: OAuthClient | None = None,
    ) -> None:
        self._profile = profile
        self._store = store if store is not None else CredentialStore()
        self._verifier = verifier if verifier is not None else AccessTokenVerifier(profile)
        self._oauth = oauth_client if oauth_client is not None else OAuthClient(profile, verifier=self._verifier)

    async def login(self, *, timeout: float = 180) -> UserSession:
        """Explicit browser action, then save. Never hold a lock during consent."""
        result = await self._oauth.login(timeout=timeout)
        return await self.save_login(result)

    async def save_login(self, result: LoginResult) -> UserSession:
        """Persist a login result privately after checking its access token."""
        if result.session.profile != self._profile:
            raise ConfigurationError("The login belongs to another Harmony profile.")

        async def save() -> UserSession:
            session = await self._verifier.verify(result.session.access_token)
            if session.principal.client_id != self._profile.client_id or session.expires_at <= datetime.now(UTC):
                raise _login_required()
            await asyncio.to_thread(self._store.write, self._profile, _credentials(result, session))
            return session

        return await self._serialized(save)

    async def get_session(self, profile: Profile) -> UserSession:
        if profile != self._profile:
            raise ConfigurationError("This session manager cannot supply credentials for another Harmony profile.")
        return await self._serialized(self._get_session)

    async def status(self) -> SessionStatus:
        """Verify/refresh locally saved credentials without probing provisioning.

        No saved/unusable session returns authenticated=false. Metadata/storage
        outages remain errors, not a claim that the user has signed out. JWT
        verification alone cannot establish remote revocation or account access.
        """
        try:
            session = await self.get_session(self._profile)
        except ClientError as exc:
            if exc.code != ErrorCode.AUTHENTICATION_REQUIRED:
                raise
            return SessionStatus(self._profile.name, False)
        return SessionStatus(
            self._profile.name,
            True,
            session.principal.subject,
            session.expires_at,
            tuple(sorted(session.principal.permissions)),
        )

    async def logout(self) -> LogoutResult:
        async def remove() -> LogoutResult:
            try:
                record = await asyncio.to_thread(self._store.read, self._profile)
            except ClientError as exc:
                if exc.code != ErrorCode.AUTHENTICATION_REQUIRED:
                    raise
                await asyncio.to_thread(self._store.delete, self._profile)
                return LogoutResult(True, "not_attempted")
            await asyncio.to_thread(self._store.delete, self._profile)
            if record is None or record.refresh_token is None:
                return LogoutResult(record is not None, "not_attempted")
            try:
                async with asyncio.timeout(30):
                    revoked = await self._oauth.revoke(record.refresh_token)
            except Exception:
                # Local deletion already succeeded. Remote failure must never
                # restore credentials or leak the revocation response/token.
                return LogoutResult(True, "failed")
            return LogoutResult(True, "succeeded" if revoked else "unsupported")

        return await self._serialized(remove)

    async def _get_session(self) -> UserSession:
        record = await asyncio.to_thread(self._store.read, self._profile)
        if record is None:
            raise _login_required()
        now = datetime.now(UTC)
        if record.refresh_token is not None and record.expires_at <= now + _REFRESH_WINDOW:
            return await self._refresh(record)
        try:
            session = await self._verifier.verify(record.access_token)
        except ClientError as exc:
            if exc.code != ErrorCode.AUTHENTICATION_REQUIRED:
                raise
            if record.refresh_token is not None:
                return await self._refresh(record)
            await asyncio.to_thread(self._store.delete, self._profile)
            raise _login_required() from None
        now = datetime.now(UTC)
        if (
            session.principal.subject != record.subject
            or session.principal.client_id != self._profile.client_id
            or session.expires_at <= now
        ):
            await asyncio.to_thread(self._store.delete, self._profile)
            raise _login_required()
        if record.refresh_token is not None and session.expires_at <= now + _REFRESH_WINDOW:
            return await self._refresh(record)
        return session

    async def _refresh(self, record: StoredCredentials) -> UserSession:
        if record.refresh_token is None:
            raise _login_required()
        started = False
        deadline = asyncio.get_running_loop().time() + 30
        try:
            async with self._oauth.http_client() as http:
                async with asyncio.timeout_at(deadline):
                    metadata = await self._oauth.discover(http)
                if not metadata.refresh_supported:
                    await asyncio.to_thread(self._store.delete, self._profile)
                    raise _login_required()
                # Persist a consumed-token marker before sending the exchange.
                # A crash/lost response cannot replay a rotating refresh token.
                await asyncio.to_thread(self._store.write, self._profile, replace(record, refresh_token=None))
                started = True
                async with asyncio.timeout_at(deadline):
                    result = await self._oauth.refresh(
                        http,
                        metadata,
                        record.refresh_token,
                        subject=record.subject,
                        scopes=record.scopes,
                        nonce=record.nonce,
                    )
                session = result.session
                if (
                    session.profile != self._profile
                    or session.principal.subject != record.subject
                    or session.principal.client_id != self._profile.client_id
                    or session.expires_at <= datetime.now(UTC)
                ):
                    raise _login_required()
                # Never put blocking keyring writes inside a cancellation
                # deadline: a worker thread must finish before lock release.
                await asyncio.to_thread(self._store.write, self._profile, _credentials(result, session))
                return session
        except Exception as exc:
            if started:
                await asyncio.to_thread(self._store.delete, self._profile)
                raise _login_required() from None
            # Discovery/storage outages before exchange do not consume a token.
            if isinstance(exc, ClientError):
                raise
            raise ClientError(
                ErrorCode.AUTHENTICATION_UNAVAILABLE,
                "Could not prepare session refresh. Check connectivity and try again.",
            ) from None

    async def _serialized[T](self, operation: Callable[[], Awaitable[T]]) -> T:
        async def locked() -> T:
            async with self._store.locked(self._profile):
                return await operation()

        task = asyncio.create_task(locked())
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            # A keyring thread or rotating exchange cannot be abandoned while
            # releasing its lock. Settle it first, then propagate cancellation.
            while not task.done():
                try:
                    await asyncio.shield(task)
                except asyncio.CancelledError:
                    continue
                except Exception:
                    break
            if not task.cancelled():
                task.exception()
            raise


def _credentials(result: LoginResult, session: UserSession) -> StoredCredentials:
    return StoredCredentials(
        session.access_token,
        result.refresh_token,
        session.principal.subject,
        session.expires_at,
        result.scopes,
        result.nonce,
    )


def _login_required() -> ClientError:
    return ClientError(
        ErrorCode.AUTHENTICATION_REQUIRED,
        "A current Harmony session is required. Run the explicit setup/login action to sign in again.",
    )
