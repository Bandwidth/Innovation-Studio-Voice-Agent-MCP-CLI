"""In-memory credentials and signed test tokens for authentication checks."""

import time
from collections.abc import Mapping
from typing import Any
from uuid import uuid4

from joserfc import jwt
from joserfc.jwk import RSAKey
from labs_auth import FetchResponse

from harmony_client.config import Profile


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
