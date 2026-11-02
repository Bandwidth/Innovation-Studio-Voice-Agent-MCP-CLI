"""In-memory credentials and signed test tokens for authentication checks."""

import asyncio
import time
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from uuid import uuid4

import httpx
from joserfc import jwt
from joserfc.jwk import RSAKey
from labs_auth import FetchResponse, Principal

from harmony_client.auth.manager import SessionManager
from harmony_client.auth.oauth_client import LoginResult, OAuthClient
from harmony_client.auth.session import AccessTokenVerifier, UserSession, VerifiedSession
from harmony_client.auth.store import CredentialStore, StoredCredentials
from harmony_client.config import Profile
from harmony_client.results import ClientError, ErrorCode


class MemoryKeyring:
    def __init__(self) -> None:
        self.values: dict[tuple[str, str], str] = {}
        self.fail = False

    def get_password(self, service: str, username: str) -> str | None:
        if self.fail:
            raise RuntimeError("sensitive-backend-detail")
        return self.values.get((service, username))

    def set_password(self, service: str, username: str, password: str) -> None:
        if self.fail:
            raise RuntimeError("sensitive-backend-detail")
        self.values[service, username] = password

    def delete_password(self, service: str, username: str) -> None:
        if self.fail:
            raise RuntimeError("sensitive-backend-detail")
        del self.values[service, username]


class AuthEnvironment:
    def __init__(self, key: RSAKey, profile: Profile) -> None:
        self.key = key
        self.profile = profile

    def metadata(self) -> dict[str, Any]:
        issuer = self.profile.issuer
        return {
            "issuer": issuer,
            "authorization_endpoint": issuer + "/oauth2/authorize",
            "token_endpoint": issuer + "/oauth2/token",
            "jwks_uri": issuer + "/jwks",
            "response_types_supported": ["code"],
            "grant_types_supported": ["authorization_code", "refresh_token"],
            "code_challenge_methods_supported": ["S256"],
            "token_endpoint_auth_methods_supported": ["none"],
            "id_token_signing_alg_values_supported": ["RS256"],
            "scopes_supported": ["openid", "profile", "offline_access"],
        }

    def jwks(self) -> dict[str, Any]:
        return {"keys": [{**self.key.as_dict(private=False), "kid": "offline-key", "use": "sig", "alg": "RS256"}]}

    async def fetch(self, url: str, *, headers: Mapping[str, str], timeout: float) -> FetchResponse:
        document = self.jwks() if url.endswith("/jwks") else self.metadata()
        return FetchResponse(200, document, {"cache-control": "max-age=3600"})

    def access_token(
        self, *, changes: dict[str, Any] | None = None, typ: str = "at+jwt", key: RSAKey | None = None
    ) -> str:
        now = int(time.time())
        claims = {
            "iss": self.profile.issuer,
            "aud": self.profile.resource,
            "sub": "user-1",
            "exp": now + 3600,
            "iat": now,
            "jti": str(uuid4()),
            "sid": str(uuid4()),
            "client_id": self.profile.client_id,
            "service_id": self.profile.issuer.rsplit("/", 1)[-1],
            "scope": " ".join(self.profile.scopes),
            "token_use": "access_token",
            "permissions": ["harmony:read", "harmony:write"],
            "grant_type": "authorization_code",
        }
        if "profile" not in self.profile.scopes:
            claims.pop("permissions")
        claims.update(changes or {})
        return jwt.encode({"alg": "RS256", "typ": typ, "kid": "offline-key"}, claims, key or self.key)

    def id_token(self, nonce: str, *, changes: dict[str, Any] | None = None) -> str:
        now = int(time.time())
        claims = {
            "iss": self.profile.issuer,
            "aud": self.profile.client_id,
            "sub": "user-1",
            "exp": now + 3600,
            "iat": now,
            "nonce": nonce,
        }
        claims.update(changes or {})
        return jwt.encode({"alg": "RS256", "kid": "offline-key"}, claims, self.key)


async def callback_request(url: str, *, host: str | None = None) -> bytes:
    parsed = urlsplit(url)
    reader, writer = await asyncio.open_connection("127.0.0.1", parsed.port)
    target = parsed.path + ("?" + parsed.query if parsed.query else "")
    writer.write(f"GET {target} HTTP/1.1\r\nHost: {host or parsed.netloc}\r\nConnection: close\r\n\r\n".encode())
    await writer.drain()
    try:
        return await asyncio.wait_for(reader.read(), 2)
    finally:
        writer.close()
        await writer.wait_closed()


class ControlledLogin(OAuthClient):
    def __init__(
        self, env: AuthEnvironment, verifier: AccessTokenVerifier, permissions: list[str] | None = None
    ) -> None:
        super().__init__(env.profile, verifier=verifier)
        self.env = env
        self.verifier = verifier
        self.permissions = permissions
        self.logins = 0

    async def login(self, *, timeout: float = 180) -> LoginResult:
        self.logins += 1
        changes = {"permissions": self.permissions} if self.permissions is not None else None
        session = await self.verifier.verify(self.env.access_token(changes=changes))
        return LoginResult(session, None, self.env.profile.scopes, "nonce")


def auth_command_dependencies(key: RSAKey, tmp_path: Path):
    profile = Profile(
        name="unit",
        api_url="https://api.unit.test",
        api_prefix="/custom/v1",
        client_id="public-test-client",
        scopes=("openid", "profile"),
    )
    env = AuthEnvironment(key, profile)
    verifier = AccessTokenVerifier(profile, fetcher=env.fetch)
    store = CredentialStore(backend=MemoryKeyring(), lock_directory=tmp_path)
    oauth = ControlledLogin(env, verifier)
    return env, verifier, store, oauth


class ControlledVerifier(AccessTokenVerifier):
    def __init__(self, profile: Profile) -> None:
        self._profile = profile
        self.expirations: dict[str, datetime] = {}
        self.subject = "user-1"
        self.error: ClientError | None = None

    async def verify(self, access_token: str) -> UserSession:
        if self.error is not None:
            raise self.error
        expiry = self.expirations[access_token]
        if expiry <= datetime.now(UTC):
            raise ClientError(ErrorCode.AUTHENTICATION_REQUIRED, "Expired test credential.")
        principal = Principal(
            subject=self.subject,
            subject_type="user",
            client_id=self._profile.client_id,
            expires_at=expiry,
            permissions=frozenset({"harmony:read"}),
        )
        return VerifiedSession(self._profile, access_token, principal, expiry)


def session_record(*, expired: bool = False, refresh: bool = True) -> StoredCredentials:
    return StoredCredentials(
        "access-1",
        "refresh-1" if refresh else None,
        "user-1",
        datetime.now(UTC) + timedelta(seconds=-10 if expired else 20),
        ("openid", "offline_access"),
        "login-nonce",
    )


def session_metadata(profile: Profile) -> dict[str, object]:
    return {
        "issuer": profile.issuer,
        "authorization_endpoint": profile.issuer + "/oauth2/authorize",
        "token_endpoint": profile.issuer + "/oauth2/token",
        "jwks_uri": profile.issuer + "/jwks",
        "response_types_supported": ["code"],
        "grant_types_supported": ["authorization_code", "refresh_token"],
        "code_challenge_methods_supported": ["S256"],
        "token_endpoint_auth_methods_supported": ["none"],
        "id_token_signing_alg_values_supported": ["RS256"],
        "scopes_supported": list(profile.scopes),
        "revocation_endpoint": profile.issuer + "/oauth2/revoke",
        "revocation_endpoint_auth_methods_supported": ["none"],
    }


def session_manager_fixture(profile: Profile, tmp_path: Path, handler):
    backend = MemoryKeyring()
    store = CredentialStore(backend=backend, lock_directory=tmp_path)
    verifier = ControlledVerifier(profile)
    verifier.expirations = {
        "access-1": datetime.now(UTC) + timedelta(seconds=20),
        "access-2": datetime.now(UTC) + timedelta(hours=1),
    }
    oauth = OAuthClient(profile, transport=httpx.MockTransport(handler), verifier=verifier)
    manager = SessionManager(profile, store=store, verifier=verifier, oauth_client=oauth)
    return manager, store, backend, verifier, oauth
