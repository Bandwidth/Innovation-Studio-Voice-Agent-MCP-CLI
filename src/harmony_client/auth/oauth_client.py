"""OAuth flows using Authlib for OIDC and verified Harmony user sessions."""

import asyncio
import math
import secrets
import webbrowser
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from threading import Thread
from typing import Any, Literal, cast
from urllib.parse import urlsplit

import httpx
from authlib.oauth2.client import OAuth2Client
from authlib.oauth2.rfc6749.parameters import prepare_token_request
from authlib.oidc.core import CodeIDToken
from joserfc import jwt
from joserfc.jwk import KeySet, KeySetSerialization

from harmony_client.auth._metadata import trusted_endpoint
from harmony_client.auth.loopback import LoopbackReceiver, validate_callback_url
from harmony_client.auth.session import Principal, Session, UserSession
from harmony_client.config import DEFAULT_DEVICE_LOGIN_TIMEOUT, DEFAULT_LOGIN_TIMEOUT, Profile
from harmony_client.results import ClientError, ConfigurationError, ErrorCode


@dataclass(frozen=True, slots=True)
class LoginResult:
    """Private handoff to the session store; never a CLI/MCP result envelope."""

    session: UserSession = field(repr=False)
    refresh_token: str | None = field(default=None, repr=False)
    scopes: tuple[str, ...] = ()
    nonce: str | None = field(default=None, repr=False)


DEVICE_GRANT = "urn:ietf:params:oauth:grant-type:device_code"


@dataclass(frozen=True, slots=True)
class DeviceAuthorization:
    """User-facing instructions only; the polling credential stays inside OAuthClient."""

    verification_uri: str
    user_code: str
    expires_in: float
    interval: int
    verification_uri_complete: str | None = None


@dataclass(frozen=True, slots=True)
class _Metadata:
    authorization_endpoint: str | None
    token_endpoint: str
    jwks_uri: str
    require_callback_issuer: bool
    refresh_supported: bool
    revocation_endpoint: str | None
    device_authorization_endpoint: str | None


class OAuthClient:
    """Explicit browser/device login, refresh, and revocation for Harmony's public client."""

    def __init__(
        self,
        profile: Profile,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        browser_opener: Callable[[str], bool] = webbrowser.open,
        browser_ready: Callable[[str, bool], None] | None = None,
        device_ready: Callable[[DeviceAuthorization], None] | None = None,
    ) -> None:
        self._profile = profile
        self._transport = transport
        self._browser_opener = browser_opener
        self._browser_ready = browser_ready
        self._device_ready = device_ready

    def with_profile(
        self,
        profile: Profile,
        *,
        browser_ready: Callable[[str, bool], None] | None = None,
        device_ready: Callable[[DeviceAuthorization], None] | None = None,
    ) -> "OAuthClient":
        """Reuse HTTP and browser dependencies with another registered public client."""
        return OAuthClient(
            profile,
            transport=self._transport,
            browser_opener=self._browser_opener,
            browser_ready=browser_ready,
            device_ready=device_ready,
        )

    async def login(self, *, timeout: float = DEFAULT_LOGIN_TIMEOUT) -> LoginResult:
        """Sign in and validate tokens; close the callback on completion or cancellation."""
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
                metadata = await self.discover(http, flow="browser")
                assert metadata.authorization_endpoint is not None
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
                    if self._browser_ready is not None:
                        self._browser_ready(url, False)
                    browser = asyncio.create_task(self._open_browser(url))
                    try:
                        response = await callback.wait(timeout=timeout)
                    finally:
                        browser.cancel()
                        await asyncio.gather(browser, return_exceptions=True)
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
                return await self._login_result(http, metadata, token_response, nonce)
        except ClientError:
            raise
        except httpx.HTTPError:
            raise ClientError(
                ErrorCode.AUTHENTICATION_UNAVAILABLE,
                "Could not reach the sign-in service. Check connectivity and try again.",
            ) from None
        except Exception:
            # Third-party exceptions can contain codes or tokens.
            raise ClientError(
                ErrorCode.AUTHENTICATION_REQUIRED, "The sign-in response could not be verified. Start login again."
            ) from None

    async def device_login(self, *, timeout: float = DEFAULT_DEVICE_LOGIN_TIMEOUT) -> LoginResult:
        """Authorize on another device without starting a browser or localhost listener."""
        profile = self._profile
        if not profile.client_id or "openid" not in profile.scopes:
            raise ConfigurationError("Device login requires a public client ID and scopes including openid.")
        if profile.resource != profile.issuer:
            raise ConfigurationError("Device login requires the configured service issuer as its resource.")
        if not math.isfinite(timeout) or timeout <= 0:
            raise ConfigurationError("Device login requires a positive, finite timeout.")
        try:
            async with self.http_client() as http:
                metadata = await self.discover(http, flow="device")
                assert metadata.device_authorization_endpoint is not None
                response = await http.post(
                    metadata.device_authorization_endpoint,
                    data={"client_id": profile.client_id, "scope": " ".join(profile.scopes)},
                    headers={"Accept": "application/json"},
                )
                if response.status_code >= 500 or response.status_code == 429:
                    raise ClientError(
                        ErrorCode.AUTHENTICATION_UNAVAILABLE, "The sign-in service is temporarily unavailable."
                    )
                if response.status_code != 200:
                    raise ClientError(
                        ErrorCode.AUTHENTICATION_REQUIRED,
                        "Device sign-in could not start. Check that the device grant is enabled for this client.",
                    )
                body = response.json()
                if not isinstance(body, dict):
                    raise ValueError("Invalid device authorization response.")
                device_code = _credential(body.get("device_code"))
                user_code = _credential(body.get("user_code"))
                verification_uri = self._endpoint(body.get("verification_uri"))
                complete_uri = body.get("verification_uri_complete")
                if complete_uri is not None:
                    if not isinstance(complete_uri, str) or any(c.isspace() or ord(c) < 32 for c in complete_uri):
                        raise ValueError("Invalid complete verification URI.")
                    if urlsplit(complete_uri)._replace(query="").geturl() != verification_uri:
                        raise ValueError("Unexpected complete verification URI.")
                lifetime = min(timeout, _positive_integer(body.get("expires_in")))
                interval = _positive_integer(body.get("interval", 5))
                instructions = DeviceAuthorization(verification_uri, user_code, lifetime, interval, complete_uri)
                async with asyncio.timeout(lifetime):
                    if self._device_ready is not None:
                        self._device_ready(instructions)
                    token_response = await self._poll_device(http, metadata, device_code, interval)
                return await self._login_result(http, metadata, token_response, None)
        except ClientError:
            raise
        except TimeoutError:
            raise ClientError(
                ErrorCode.AUTHENTICATION_REQUIRED, "Device sign-in timed out. Start again to get a new user code."
            ) from None
        except httpx.HTTPError:
            raise ClientError(
                ErrorCode.AUTHENTICATION_UNAVAILABLE, "Could not reach the device sign-in service. Try again."
            ) from None
        except Exception:
            raise ClientError(
                ErrorCode.AUTHENTICATION_REQUIRED, "The device sign-in response could not be verified. Start again."
            ) from None

    async def _poll_device(
        self, http: httpx.AsyncClient, metadata: _Metadata, device_code: str, interval: int
    ) -> httpx.Response:
        while True:
            await asyncio.sleep(interval)
            try:
                response = await http.post(
                    metadata.token_endpoint,
                    data={"grant_type": DEVICE_GRANT, "device_code": device_code, "client_id": self._profile.client_id},
                    headers={"Accept": "application/json"},
                )
            except httpx.TimeoutException:
                interval *= 2
                continue
            if response.status_code == 200:
                return response
            if response.status_code >= 500 or response.status_code == 429:
                raise ClientError(
                    ErrorCode.AUTHENTICATION_UNAVAILABLE, "The device sign-in service is temporarily unavailable."
                )
            body = response.json()
            error = body.get("error") if isinstance(body, dict) else None
            if response.status_code == 400 and error == "authorization_pending":
                continue
            if response.status_code == 400 and error == "slow_down":
                interval += 5
                continue
            message = {
                "access_denied": "Device sign-in was declined. Start again if you want to sign in.",
                "expired_token": "The device user code expired. Start again to get a new code.",
            }.get(error if isinstance(error, str) else "", "Device sign-in failed. Start again to get a new code.")
            raise ClientError(ErrorCode.AUTHENTICATION_REQUIRED, message)

    async def _login_result(
        self, http: httpx.AsyncClient, metadata: _Metadata, response: httpx.Response, nonce: str | None
    ) -> LoginResult:
        oauth = OAuth2Client(session=None, client_id=self._profile.client_id, token_endpoint_auth_method="none")
        token = oauth.parse_response_token(response)
        access_token, id_token = _credential(token.get("access_token")), _credential(token.get("id_token"))
        if str(token.get("token_type", "")).lower() != "bearer":
            raise ValueError("Unexpected token type.")
        refresh_token = token.get("refresh_token")
        if refresh_token is not None:
            refresh_token = _credential(refresh_token)
        granted_scope = token.get("scope", " ".join(self._profile.scopes))
        if not isinstance(granted_scope, str) or "openid" not in granted_scope.split():
            raise ValueError("Missing OIDC scope.")
        claims = await self._verify_id_token(
            http, metadata, id_token, access_token, nonce, require_nonce=nonce is not None
        )
        session = self._session(access_token, claims["sub"], token.get("expires_in"))
        return LoginResult(session, refresh_token, tuple(granted_scope.split()), nonce)

    async def _open_browser(self, url: str) -> None:
        loop = asyncio.get_running_loop()
        result: asyncio.Future[bool] = loop.create_future()

        def report(opened: bool) -> None:
            if not result.done():
                result.set_result(opened)

        def launch() -> None:
            try:
                opened = bool(self._browser_opener(url))
            except Exception:
                opened = False
            with suppress(RuntimeError):
                loop.call_soon_threadsafe(report, opened)

        # A blocked OS browser opener must not hold up callback processing or process shutdown.
        Thread(target=launch, daemon=True, name="harmony-browser").start()
        opened = await result
        if self._browser_ready is not None:
            self._browser_ready(url, opened)

    async def revoke_unsaved(self, refresh_token: str | None) -> None:
        """Bound cleanup of a known new credential without replacing the primary error."""
        if refresh_token is not None:
            with suppress(Exception):
                async with asyncio.timeout(30):
                    await self.revoke(refresh_token)

    async def discover(self, http: httpx.AsyncClient, *, flow: Literal["browser", "device"] | None = None) -> _Metadata:
        profile = self._profile
        document = await _get_json(http, profile.issuer.rstrip("/") + "/.well-known/openid-configuration")
        if document.get("issuer") != profile.issuer:
            raise ConfigurationError("The discovered authentication issuer does not match the configured issuer.")
        requirements = [
            ("token_endpoint_auth_methods_supported", "none"),
            ("id_token_signing_alg_values_supported", "RS256"),
        ]
        if flow == "browser":
            requirements += [
                ("response_types_supported", "code"),
                ("grant_types_supported", "authorization_code"),
                ("code_challenge_methods_supported", "S256"),
            ]
        elif flow == "device":
            requirements.append(("grant_types_supported", DEVICE_GRANT))
        for name, required in requirements:
            values = document.get(name)
            if not isinstance(values, list) or required not in values:
                raise ConfigurationError(
                    "The auth service does not advertise the requested public-client OIDC sign-in flow."
                )
        advertised_scopes = document.get("scopes_supported")
        if isinstance(advertised_scopes, list) and not set(profile.scopes).issubset(advertised_scopes):
            raise ConfigurationError("The configured login scopes are not advertised by the auth service.")
        endpoints: list[str] = []
        for name in ("token_endpoint", "jwks_uri"):
            value = document.get(name)
            if not isinstance(value, str):
                raise ConfigurationError("The auth service did not advertise the required login endpoints.")
            endpoints.append(self._endpoint(value))
        authorization = document.get("authorization_endpoint")
        if flow == "browser" and not isinstance(authorization, str):
            raise ConfigurationError("The auth service did not advertise the browser login endpoint.")
        device = document.get("device_authorization_endpoint")
        if flow == "device" and not isinstance(device, str):
            raise ConfigurationError("The auth service did not advertise a device authorization endpoint.")
        revocation = document.get("revocation_endpoint")
        revocation_methods = document.get("revocation_endpoint_auth_methods_supported", [])
        revocation_endpoint = (
            self._endpoint(revocation)
            if isinstance(revocation, str) and isinstance(revocation_methods, list) and "none" in revocation_methods
            else None
        )
        return _Metadata(
            self._endpoint(authorization) if isinstance(authorization, str) else None,
            endpoints[0],
            endpoints[1],
            document.get("authorization_response_iss_parameter_supported") is True,
            "refresh_token" in document.get("grant_types_supported", []),
            revocation_endpoint,
            self._endpoint(device) if isinstance(device, str) else None,
        )

    def _endpoint(self, value: object) -> str:
        return trusted_endpoint(self._profile.issuer, value)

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
        """Exchange once under the session lock, after marking the old refresh token consumed."""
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
            session = self._session(access_token, subject, token.get("expires_in"))
            # RFC 6749 permits retaining the token after verified success without a replacement.
            return LoginResult(session, rotated or refresh_token, tuple(granted_scope.split()), nonce)
        except Exception:
            raise ClientError(
                ErrorCode.AUTHENTICATION_REQUIRED,
                "The session could not be refreshed safely. Sign in again; the refresh request will not be retried.",
            ) from None

    def _session(self, access_token: str, subject: str, expires_in: Any) -> UserSession:
        if isinstance(expires_in, bool):
            raise ValueError("Invalid token lifetime.")
        lifetime = float(expires_in)
        if not math.isfinite(lifetime) or lifetime <= 0:
            raise ValueError("Missing or invalid token lifetime.")
        return Session(self._profile, access_token, Principal(subject), datetime.now(UTC) + timedelta(seconds=lifetime))

    async def revoke(self, refresh_token: str) -> bool:
        """Attempt public-client refresh-token revocation; never retry."""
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


def _positive_integer(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError("Expected a positive number of seconds.")
    return value


async def _get_json(http: httpx.AsyncClient, url: str) -> dict[str, Any]:
    response = await http.get(url, headers={"Accept": "application/json"})
    if response.status_code != 200:
        raise ClientError(ErrorCode.AUTHENTICATION_UNAVAILABLE, "The authentication metadata is unavailable.")
    document = response.json()
    if not isinstance(document, dict):
        raise ClientError(ErrorCode.AUTHENTICATION_UNAVAILABLE, "The authentication metadata is invalid.")
    return document
