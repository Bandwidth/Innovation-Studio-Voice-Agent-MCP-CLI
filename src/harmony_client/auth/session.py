"""Verified user identity, sessions, and the shared session acquisition contract."""

import math
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal, Protocol

from joserfc import jwt
from joserfc.errors import JoseError
from joserfc.jwk import RSAKey
from joserfc.jws import extract_compact

from harmony_client.auth._metadata import AsyncFetcher, MetadataCache, fetch_metadata, trusted_endpoint
from harmony_client.auth._metadata import FetchResponse as FetchResponse
from harmony_client.config import Profile
from harmony_client.results import ClientError, ErrorCode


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
    """Verify user access tokens against configured issuer keys and API audience."""

    def __init__(self, profile: Profile, *, fetcher: AsyncFetcher | None = None) -> None:
        self._profile = profile
        fetch = fetcher if fetcher is not None else fetch_metadata
        self._discovery = MetadataCache[str](fetch)
        self._keys = MetadataCache[dict[str, RSAKey]](fetch)
        self._claims = jwt.JWTClaimsRegistry(
            leeway=60,
            iss={"essential": True, "value": profile.issuer},
            aud={"essential": True, "value": profile.resource},
            exp={"essential": True},
            iat={"essential": True},
            sub={"essential": True},
            jti={"essential": True},
            client_id={"essential": True},
            service_id={"essential": True},
            sid={"essential": True},
            scope={"essential": True, "allow_blank": True},
            token_use={"essential": True, "value": "access_token"},
        )

    async def verify(self, access_token: str) -> UserSession:
        """Verify signature and claims before constructing a credential-free identity."""
        try:
            if (
                not isinstance(access_token, str)
                or not access_token
                or any(ord(char) < 33 or ord(char) > 126 for char in access_token)
            ):
                raise ValueError("Malformed credential.")
            # Unverified headers select only a key from the configured issuer.
            header = extract_compact(access_token.encode("ascii")).protected
            typ, kid = header.get("typ"), header.get("kid")
            if (
                header.get("alg") != "RS256"
                or not isinstance(typ, str)
                or typ.strip().lower().removeprefix("application/") != "at+jwt"
                or not isinstance(kid, str)
                or not kid
            ):
                raise ValueError("Unsupported access-token header.")
            uri = await self._discovery.get(
                self._profile.issuer.rstrip("/") + "/.well-known/openid-configuration", self._jwks_uri
            )
            keys = await self._keys.get(uri, _signing_keys)
            key = keys.get(kid)
            if key is None:
                key = (await self._keys.get(uri, _signing_keys, force=True)).get(kid)
            if key is None:
                raise ValueError("Unknown signing key.")
            decoded = jwt.decode(access_token, key, algorithms=["RS256"])
            principal = self._principal(decoded.claims)
            assert principal.expires_at is not None
            return VerifiedSession(self._profile, access_token, principal, principal.expires_at)
        except ClientError:
            raise
        except (JoseError, ValueError, TypeError, KeyError, OverflowError, OSError):
            raise ClientError(
                ErrorCode.AUTHENTICATION_REQUIRED,
                "A valid Harmony user access token is required. Sign in again to continue.",
            ) from None
        except Exception:
            # Library exceptions may contain credentials or claims.
            raise ClientError(
                ErrorCode.AUTHENTICATION_UNAVAILABLE,
                "The user session could not be verified. Try again later.",
            ) from None

    def _jwks_uri(self, document: object) -> str:
        if not isinstance(document, dict) or document.get("issuer") != self._profile.issuer:
            raise ValueError("Authentication discovery issuer does not match the profile.")
        return trusted_endpoint(self._profile.issuer, document.get("jwks_uri"))

    def _principal(self, claims: dict[str, Any]) -> Principal:
        for name in ("exp", "iat", "nbf"):
            if name in claims:
                value = claims[name]
                if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
                    raise ValueError("Invalid token time claim.")
        self._claims.validate(claims)
        for name in ("sub", "client_id", "service_id", "sid", "jti"):
            if not isinstance(claims[name], str) or not claims[name]:
                raise ValueError("Missing user identity claim.")
        if claims.get("grant_type") == "client_credentials" or not isinstance(claims["scope"], (str, list)):
            raise ValueError("A user session is required.")
        return Principal(
            subject=claims["sub"],
            subject_type="user",
            client_id=claims["client_id"],
            scopes=_grants(claims["scope"]),
            permissions=_grants(claims.get("permissions")),
            expires_at=datetime.fromtimestamp(claims["exp"], UTC),
        )


def _grants(value: object) -> frozenset[str]:
    if isinstance(value, str):
        return frozenset(value.split())
    if isinstance(value, list):
        return frozenset(item for item in value if isinstance(item, str) and item)
    return frozenset()


def _signing_keys(document: object) -> dict[str, RSAKey]:
    if not isinstance(document, dict) or not isinstance(document.get("keys"), list):
        raise ValueError("Missing authentication keys.")
    keys = {}
    for raw in document["keys"]:
        if not isinstance(raw, dict):
            raise ValueError("Malformed signing key.")
        if raw.get("kty") != "RSA" or raw.get("use", "sig") != "sig" or raw.get("alg", "RS256") != "RS256":
            continue
        operations = raw.get("key_ops")
        if operations is not None and (not isinstance(operations, list) or "verify" not in operations):
            continue
        kid = raw.get("kid")
        if not isinstance(kid, str) or not kid or kid in keys:
            raise ValueError("Signing keys require unique identifiers.")
        if any(name in raw for name in ("d", "p", "q", "dp", "dq", "qi", "oth")):
            raise ValueError("Discovery must provide public signing keys.")
        keys[kid] = RSAKey.import_key(raw)
    if not keys:
        raise ValueError("No supported authentication signing keys.")
    return keys
