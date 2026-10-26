"""Public-client login, refresh, and revocation; no storage or startup side effects.

Authlib owns OAuth request construction and OIDC claim checks. Its transport-
independent APIs reuse the project's HTTPX stack; labs-auth owns verification
of the resulting REST access token. No secret or alternate REST audience exists.
"""

import asyncio
import math
import secrets
import webbrowser
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, cast
from urllib.parse import urlsplit

import httpx
from authlib.oauth2.client import OAuth2Client
from authlib.oauth2.rfc6749.parameters import prepare_token_request
from authlib.oidc.core import CodeIDToken
from joserfc import jwt
from joserfc.jwk import KeySet, KeySetSerialization

from harmony_client.auth.loopback import LoopbackReceiver, validate_callback_url
from harmony_client.auth.session import AccessTokenVerifier, UserSession
from harmony_client.config import Profile
from harmony_client.results import ClientError, ConfigurationError, ErrorCode


@dataclass(frozen=True, slots=True)
class LoginResult:
    """Private handoff to the session store; never a CLI/MCP result envelope."""

    session: UserSession = field(repr=False)
    refresh_token: str | None = field(default=None, repr=False)
    scopes: tuple[str, ...] = ()
    nonce: str | None = field(default=None, repr=False)


@dataclass(frozen=True, slots=True)
class _Metadata:
    authorization_endpoint: str
    token_endpoint: str
    jwks_uri: str
    require_callback_issuer: bool
    refresh_supported: bool
    revocation_endpoint: str | None


class OAuthClient:
    """Acquire, refresh, or revoke the existing service's public-client tokens.

    The optional transport, verifier, and browser opener are controlled seams.
    Construction opens no sockets/browser. Only login() opens the browser.
    Each login has independent in-memory
    state/nonce/verifier; no authorization codes or tokens are logged or saved.
    """

    def __init__(
        self,
        profile: Profile,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        verifier: AccessTokenVerifier | None = None,
        browser_opener: Callable[[str], bool] = webbrowser.open,
    ) -> None:
        self._profile = profile
        self._transport = transport
        self._verifier = verifier if verifier is not None else AccessTokenVerifier(profile)
        self._browser_opener = browser_opener

    async def login(self, *, timeout: float = 180) -> LoginResult:
        """Sign in, validate both token types, and return only a verified session.

        Cancellation propagates and closes the callback. A closed browser times
        out; an OAuth denial yields a safe error. Code exchange is never retried.
        """
        profile = self._profile
        if not profile.client_id or "openid" not in profile.scopes:
            raise ConfigurationError(
                "Browser login requires a registered public client ID and scopes including openid."
            )
        validate_callback_url(profile.callback_url)
        if not math.isfinite(timeout) or timeout <= 0:
            raise ConfigurationError("Browser login requires a positive, finite timeout.")
        state, nonce, code_verifier = (secrets.token_urlsafe(32) for _ in range(3))
        oauth = OAuth2Client(
            session=None,
            client_id=profile.client_id,
            token_endpoint_auth_method="none",
            scope=" ".join(profile.scopes),
            redirect_uri=profile.callback_url,
            code_challenge_method="S256",
        )
        try:
            async with httpx.AsyncClient(transport=self._transport, timeout=30, follow_redirects=False) as http:
                metadata = await self.discover(http)
                async with LoopbackReceiver(
                    profile.callback_url, state, profile.issuer, require_issuer=metadata.require_callback_issuer
                ) as callback:
                    url, _ = oauth.create_authorization_url(
                        metadata.authorization_endpoint,
                        state=state,
                        code_verifier=code_verifier,
                        nonce=nonce,
                        resource=profile.resource,
                    )
                    if not await asyncio.to_thread(self._browser_opener, url):
                        raise ClientError(
                            ErrorCode.AUTHENTICATION_REQUIRED,
                            "Could not open the sign-in browser. Check the default browser and start login again.",
                        )
                    response = await callback.wait(timeout=timeout)
                if response.denied or response.code is None:
                    raise ClientError(
                        ErrorCode.AUTHENTICATION_REQUIRED, "Browser sign-in was declined or failed. Start login again."
                    )
                body = prepare_token_request(
                    "authorization_code",
                    client_id=profile.client_id,
                    code=response.code,
                    code_verifier=code_verifier,
                    redirect_uri=profile.callback_url,
                    resource=profile.resource,
                )
                token_response = await http.post(
                    metadata.token_endpoint,
                    content=body,
                    headers={"Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"},
                )
                if token_response.status_code >= 500 or token_response.status_code == 429:
                    raise ClientError(
                        ErrorCode.AUTHENTICATION_UNAVAILABLE, "The sign-in service is temporarily unavailable."
                    )
                if token_response.status_code != 200:
                    raise ClientError(
                        ErrorCode.AUTHENTICATION_REQUIRED, "The sign-in code could not be exchanged. Start login again."
                    )
                token = oauth.parse_response_token(token_response)
                access_token = _credential(token.get("access_token"))
                id_token = _credential(token.get("id_token"))
                if str(token.get("token_type", "")).lower() != "bearer":
                    raise ValueError("Unexpected token type.")
                refresh_token = token.get("refresh_token")
                if refresh_token is not None:
                    refresh_token = _credential(refresh_token)
                granted_scope = token.get("scope", " ".join(profile.scopes))
                if not isinstance(granted_scope, str) or "openid" not in granted_scope.split():
                    raise ValueError("Missing OIDC scope.")
                claims = await self._verify_id_token(http, metadata, id_token, access_token, nonce)
                session = await self._verifier.verify(access_token)
                if (
                    session.profile != profile
                    or session.principal.subject != claims["sub"]
                    or session.principal.client_id != profile.client_id
                ):
                    raise ValueError("The verified tokens do not identify the same login.")
                return LoginResult(session, refresh_token, tuple(granted_scope.split()), nonce)
        except ClientError:
            raise
        except httpx.HTTPError:
            raise ClientError(
                ErrorCode.AUTHENTICATION_UNAVAILABLE,
                "Could not reach the sign-in service. Check connectivity and try again.",
            ) from None
        except Exception:
            # Third-party exceptions can contain responses, URLs, codes or JWTs.
            # Cancellation is a BaseException and intentionally propagates.
            raise ClientError(
                ErrorCode.AUTHENTICATION_REQUIRED, "The sign-in response could not be verified. Start login again."
            ) from None

    async def discover(self, http: httpx.AsyncClient) -> _Metadata:
        profile = self._profile
        document = await _get_json(http, profile.issuer.rstrip("/") + "/.well-known/openid-configuration")
        if document.get("issuer") != profile.issuer:
            raise ConfigurationError("The discovered authentication issuer does not match the configured issuer.")
        for name, required in (
            ("response_types_supported", "code"),
            ("grant_types_supported", "authorization_code"),
            ("code_challenge_methods_supported", "S256"),
            ("token_endpoint_auth_methods_supported", "none"),
            ("id_token_signing_alg_values_supported", "RS256"),
        ):
            values = document.get(name)
            if not isinstance(values, list) or required not in values:
                raise ConfigurationError(
                    "The auth service does not advertise the required public-client PKCE/OIDC flow."
                )
        advertised_scopes = document.get("scopes_supported")
        if isinstance(advertised_scopes, list) and not set(profile.scopes).issubset(advertised_scopes):
            raise ConfigurationError("The configured login scopes are not advertised by the auth service.")
        endpoints: list[str] = []
        for name in ("authorization_endpoint", "token_endpoint", "jwks_uri"):
            value = document.get(name)
            if not isinstance(value, str):
                raise ConfigurationError("The auth service did not advertise the required login endpoints.")
            endpoints.append(self._endpoint(value))
        revocation = document.get("revocation_endpoint")
        revocation_methods = document.get("revocation_endpoint_auth_methods_supported", [])
        revocation_endpoint = (
            self._endpoint(revocation)
            if isinstance(revocation, str) and isinstance(revocation_methods, list) and "none" in revocation_methods
            else None
        )
        return _Metadata(
            endpoints[0],
            endpoints[1],
            endpoints[2],
            document.get("authorization_response_iss_parameter_supported") is True,
            "refresh_token" in document["grant_types_supported"],
            revocation_endpoint,
        )

    def _endpoint(self, value: str) -> str:
        issuer, endpoint = urlsplit(self._profile.issuer), urlsplit(value)
        if (
            (endpoint.scheme, endpoint.hostname, endpoint.port) != (issuer.scheme, issuer.hostname, issuer.port)
            or endpoint.username is not None
            or endpoint.password is not None
            or endpoint.query
            or endpoint.fragment
        ):
            raise ConfigurationError("Login endpoints must use the configured authentication origin.")
        return value

    def http_client(self) -> httpx.AsyncClient:
        """One scoped client for a session transaction; no redirects or retries."""
        return httpx.AsyncClient(transport=self._transport, timeout=30, follow_redirects=False)

    async def refresh(
        self,
        http: httpx.AsyncClient,
        metadata: _Metadata,
        refresh_token: str,
        *,
        subject: str,
        scopes: tuple[str, ...],
        nonce: str | None,
    ) -> LoginResult:
        """Exchange once. Caller holds the profile lock and persists rotation.

        The caller marks the old refresh credential as consumed before this
        method. Lost/malformed responses must never trigger a replay of it.
        """
        if not metadata.refresh_supported or not self._profile.client_id:
            raise ClientError(ErrorCode.AUTHENTICATION_REQUIRED, "This session requires another browser sign-in.")
        try:
            body = prepare_token_request(
                "refresh_token",
                refresh_token=_credential(refresh_token),
                client_id=self._profile.client_id,
                resource=self._profile.resource,
            )
            response = await http.post(
                metadata.token_endpoint,
                content=body,
                headers={"Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"},
            )
            if response.status_code != 200:
                raise ValueError("Refresh was rejected or its outcome is uncertain.")
            oauth = OAuth2Client(session=None, client_id=self._profile.client_id, token_endpoint_auth_method="none")
            token = oauth.parse_response_token(response)
            access_token = _credential(token.get("access_token"))
            if str(token.get("token_type", "")).lower() != "bearer":
                raise ValueError("Unexpected token type.")
            rotated = token.get("refresh_token")
            if rotated is not None:
                rotated = _credential(rotated)
            granted_scope = token.get("scope", " ".join(scopes))
            if not isinstance(granted_scope, str) or not set(granted_scope.split()).issubset(scopes):
                raise ValueError("Unexpected refresh scopes.")
            if token.get("id_token") is not None:
                claims = await self._verify_id_token(
                    http, metadata, _credential(token["id_token"]), access_token, nonce, require_nonce=False
                )
                if claims["sub"] != subject:
                    raise ValueError("Refreshed ID token changed identity.")
            session = await self._verifier.verify(access_token)
            if session.principal.subject != subject or session.principal.client_id != self._profile.client_id:
                raise ValueError("Refreshed access token changed identity or client.")
            # RFC 6749 permits an unchanged refresh token when no replacement
            # is issued. Reuse is allowed only after a verified success response.
            return LoginResult(session, rotated or refresh_token, tuple(granted_scope.split()), nonce)
        except Exception:
            raise ClientError(
                ErrorCode.AUTHENTICATION_REQUIRED,
                "The session could not be refreshed safely. Sign in again; the refresh request will not be retried.",
            ) from None

    async def revoke(self, refresh_token: str) -> bool:
        """Attempt public-client revocation after local deletion; never retry."""
        if not self._profile.client_id:
            return False
        async with self.http_client() as http:
            metadata = await self.discover(http)
            if metadata.revocation_endpoint is None:
                return False
            response = await http.post(
                metadata.revocation_endpoint,
                data={
                    "client_id": self._profile.client_id,
                    "token": _credential(refresh_token),
                    "token_type_hint": "refresh_token",
                },
            )
            if response.status_code != 200:
                raise ClientError(
                    ErrorCode.AUTHENTICATION_UNAVAILABLE, "The sign-in service could not revoke the session."
                )
            return True

    async def _verify_id_token(
        self,
        http: httpx.AsyncClient,
        metadata: _Metadata,
        id_token: str,
        access_token: str,
        nonce: str | None,
        *,
        require_nonce: bool = True,
    ) -> CodeIDToken:
        document = await _get_json(http, metadata.jwks_uri)
        if not isinstance(document.get("keys"), list):
            raise ValueError("Missing authentication signing keys.")
        keys = KeySet.import_key_set(cast(KeySetSerialization, document))
        decoded = jwt.decode(id_token, keys, algorithms=["RS256"])
        if "nonce" in decoded.claims and nonce is None:
            raise ValueError("Unexpected ID-token nonce.")
        claims = CodeIDToken(
            decoded.claims,
            decoded.header,
            options={
                "iss": {"essential": True, "value": self._profile.issuer},
                "aud": {"essential": True, "value": self._profile.client_id},
            },
            params={
                "nonce": nonce if require_nonce or "nonce" in decoded.claims else None,
                "client_id": self._profile.client_id,
                "access_token": access_token,
            },
        )
        claims.validate(leeway=60)
        if not isinstance(claims.get("sub"), str) or not claims["sub"]:
            raise ValueError("Missing ID-token subject.")
        return claims


class BrowserLogin(OAuthClient):
    """Compatible explicit login entrypoint; shared sessions use OAuthClient."""


def _credential(value: Any) -> str:
    if not isinstance(value, str) or not value or any(ord(char) < 33 or ord(char) > 126 for char in value):
        raise ValueError("Missing or malformed credential.")
    return value


async def _get_json(http: httpx.AsyncClient, url: str) -> dict[str, Any]:
    response = await http.get(url, headers={"Accept": "application/json"})
    if response.status_code != 200:
        raise ClientError(ErrorCode.AUTHENTICATION_UNAVAILABLE, "The authentication metadata is unavailable.")
    document = response.json()
    if not isinstance(document, dict):
        raise ClientError(ErrorCode.AUTHENTICATION_UNAVAILABLE, "The authentication metadata is invalid.")
    return document
