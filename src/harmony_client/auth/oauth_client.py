"""Explicit public-client browser login; no storage, refresh, or startup side effects.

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


@dataclass(frozen=True, slots=True)
class _Metadata:
    authorization_endpoint: str
    token_endpoint: str
    jwks_uri: str
    require_callback_issuer: bool


class BrowserLogin:
    """Perform one login only when login() is explicitly awaited by setup/auth.

    The optional transport, verifier, and browser opener are controlled seams.
    Construction opens no sockets/browser. Each login has independent in-memory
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
                metadata = await self._discover(http)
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
                return LoginResult(session, refresh_token, tuple(granted_scope.split()))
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

    async def _discover(self, http: httpx.AsyncClient) -> _Metadata:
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
        issuer = urlsplit(profile.issuer)
        for name in ("authorization_endpoint", "token_endpoint", "jwks_uri"):
            value = document.get(name)
            if not isinstance(value, str):
                raise ConfigurationError("The auth service did not advertise the required login endpoints.")
            endpoint = urlsplit(value)
            if (
                (endpoint.scheme, endpoint.hostname, endpoint.port) != (issuer.scheme, issuer.hostname, issuer.port)
                or endpoint.username is not None
                or endpoint.password is not None
                or endpoint.query
                or endpoint.fragment
            ):
                raise ConfigurationError("Login endpoints must use the configured authentication origin.")
            endpoints.append(value)
        return _Metadata(
            endpoints[0],
            endpoints[1],
            endpoints[2],
            document.get("authorization_response_iss_parameter_supported") is True,
        )

    async def _verify_id_token(
        self, http: httpx.AsyncClient, metadata: _Metadata, id_token: str, access_token: str, nonce: str
    ) -> CodeIDToken:
        document = await _get_json(http, metadata.jwks_uri)
        if not isinstance(document.get("keys"), list):
            raise ValueError("Missing authentication signing keys.")
        keys = KeySet.import_key_set(cast(KeySetSerialization, document))
        decoded = jwt.decode(id_token, keys, algorithms=["RS256"])
        claims = CodeIDToken(
            decoded.claims,
            decoded.header,
            options={
                "iss": {"essential": True, "value": self._profile.issuer},
                "aud": {"essential": True, "value": self._profile.client_id},
            },
            params={"nonce": nonce, "client_id": self._profile.client_id, "access_token": access_token},
        )
        claims.validate(leeway=60)
        if not isinstance(claims.get("sub"), str) or not claims["sub"]:
            raise ValueError("Missing ID-token subject.")
        return claims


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
