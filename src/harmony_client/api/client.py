"""Authenticated provisioning requests with schema validation and safe result mapping."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping
from copy import deepcopy
from dataclasses import dataclass, field, replace
from types import TracebackType
from typing import Any
from urllib.parse import quote, unquote
from uuid import UUID

import httpx
from jsonschema import Draft202012Validator, FormatChecker
from uuid_utils import uuid7

from harmony_client.api.catalog import load_catalog
from harmony_client.api.errors import client_error_result, failed_request, response_result, retry_after_seconds
from harmony_client.auth.session import SessionProvider, VerifiedSession
from harmony_client.config import Profile
from harmony_client.contracts.schema import OperationBinding
from harmony_client.results import ApiResult, ClientError, ErrorCode, JsonValue, ValidationIssue


def _new_event_id() -> UUID:
    return UUID(str(uuid7()))


@dataclass(slots=True)
class Invocation:
    """Correlate REST steps while preserving the event ID for the first mutation.

    Prerequisite reads reuse that ID; each additional mutation gets a new UUIDv7.
    """

    event_id: UUID = field(default_factory=_new_event_id)
    request_id: str | None = None
    progress: Callable[[str], Awaitable[None]] | None = field(default=None, repr=False)
    _mutations: int = field(default=0, init=False, repr=False)
    request_count: int = field(default=0, init=False)
    last_request_event_id: str | None = field(default=None, init=False)

    def __post_init__(self) -> None:
        if not isinstance(self.event_id, UUID):
            raise ValueError("Invocation event ID must be a UUID.")
        if self.request_id is not None and (
            not isinstance(self.request_id, str)
            or not self.request_id
            or any(ord(char) < 33 or ord(char) > 126 for char in self.request_id)
        ):
            raise ValueError("Invocation request ID must be a nonempty printable ASCII identifier.")

    def headers(self, *, read_only: bool) -> dict[str, str]:
        event_id = self.event_id if self._mutations == 0 else _new_event_id()
        if not read_only:
            self._mutations += 1
        headers = {"X-Event-ID": str(event_id)}
        self.request_count += 1
        self.last_request_event_id = str(event_id)
        if self.request_id is not None:
            headers["X-Request-ID"] = self.request_id
        return headers


def _invalid(path: tuple[str | int, ...], rule: str) -> ClientError:
    return ClientError(
        ErrorCode.INVALID_ARGUMENTS,
        "Invalid provisioning operation arguments.",
        issues=(ValidationIssue(path, rule),),
    )


def _request_path(binding: OperationBinding, arguments: Mapping[str, JsonValue]) -> str:
    path = binding.path
    for name in binding.path_parameters:
        value = str(arguments[name])
        catch_all = "{" + name + ":path}" in binding.operation.path
        # Check decoded forms too: the gateway adds another URL-decoding hop.
        decoded = value
        for _ in range(len(value) + 1):
            if (
                not decoded
                or any(part in {".", ".."} for part in decoded.split("/"))
                or ("/" in decoded and not catch_all)
                or "\\" in decoded
                or any(ord(char) < 32 or ord(char) == 127 for char in decoded)
            ):
                raise _invalid((name,), "path_segment")
            updated = unquote(decoded)
            if updated == decoded:
                break
            decoded = updated
        path = path.replace("{" + name + "}", quote(value, safe=""))
    return path


def _query_parameters(binding: OperationBinding, arguments: Mapping[str, JsonValue]) -> list[tuple[str, str]]:
    query = []
    for name in binding.query_parameters:
        if name not in arguments or arguments[name] is None:
            continue
        values = arguments[name]
        for value in values if isinstance(values, list) else [values]:
            query.append((name, str(value).lower() if isinstance(value, bool) else str(value)))
    return query


class ProvisioningClient[PrincipalT]:
    """Profile-bound HTTP client that obtains a current session for each request."""

    def __init__(
        self,
        profile: Profile,
        session_provider: SessionProvider[PrincipalT],
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._profile = profile
        self._sessions = session_provider
        self._transport = transport
        self._bindings = load_catalog(api_prefix=profile.api_prefix)
        self._validators = {
            name: Draft202012Validator(binding.input_schema, format_checker=FormatChecker())
            for name, binding in self._bindings.items()
        }
        self._client: httpx.AsyncClient | None = None

    @property
    def profile(self) -> Profile:
        return self._profile

    async def _get_session(self, authorize: Callable[[PrincipalT], None] | None = None) -> VerifiedSession[PrincipalT]:
        session = await self._sessions.get_session(self._profile)
        if session.profile != self._profile:
            raise ClientError(ErrorCode.AUTHENTICATION_REQUIRED, "The available session belongs to another profile.")
        if authorize is not None:
            authorize(session.principal)
        token = session.access_token
        if not isinstance(token, str) or not token or any(ord(char) < 33 or ord(char) > 126 for char in token):
            raise ClientError(
                ErrorCode.AUTHENTICATION_REQUIRED, "The session provider returned an invalid access token."
            )
        return session

    async def check_session(self, authorize: Callable[[PrincipalT], None]) -> None:
        """Authorize local-only operations through the same verified session boundary."""
        try:
            await self._get_session(authorize)
        except ClientError:
            raise
        except Exception:
            raise ClientError(
                ErrorCode.AUTHENTICATION_UNAVAILABLE, "Harmony session verification is unavailable."
            ) from None

    async def __aenter__(self) -> ProvisioningClient[PrincipalT]:
        if self._client is not None:
            raise RuntimeError("A provisioning client lifecycle can only be entered once.")
        self._client = httpx.AsyncClient(
            base_url=self._profile.api_url.rstrip("/"),
            follow_redirects=False,
            timeout=60.0,
            transport=self._transport,
        )
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        if self._client is not None:
            await self._client.aclose()

    def can_poll(self, name: str) -> bool:
        """Only reviewed read-only GET bindings qualify for projection polling."""
        binding = self._bindings.get(name)
        return binding is not None and binding.operation.read_only and binding.operation.method == "GET"

    async def execute(
        self,
        name: str,
        arguments: Mapping[str, JsonValue],
        invocation: Invocation | None = None,
        *,
        authorize: Callable[[PrincipalT], None] | None = None,
    ) -> ApiResult:
        """Validate, authenticate, and send once; share Invocation across dependent steps."""
        client = self._client
        if client is None or client.is_closed:
            raise RuntimeError("Use the provisioning client inside its async context.")
        context = invocation if invocation is not None else Invocation()
        event_id = str(context.event_id)
        request_id = context.request_id
        sent = False
        binding = self._bindings.get(name)
        if binding is None:
            return client_error_result(
                ClientError(ErrorCode.UNKNOWN_TOOL, "Unknown provisioning operation."),
                event_id=event_id,
                request_id=request_id,
            )
        try:
            if not isinstance(arguments, Mapping):
                raise _invalid((), "object")
            supplied = deepcopy(dict(arguments))
            issues = tuple(
                ValidationIssue(tuple(error.absolute_path), str(error.validator))
                for error in self._validators[name].iter_errors(supplied)
            )
            if issues:
                raise ClientError(
                    ErrorCode.INVALID_ARGUMENTS, "Invalid provisioning operation arguments.", issues=issues
                )
            path = _request_path(binding, supplied)
            query = _query_parameters(binding, supplied)
            body = {key: supplied[key] for key in binding.body_parameters if key in supplied}
            session = await self._get_session(authorize)
            token = session.access_token
            kwargs: dict[str, Any] = {"params": query}
            if body or binding.body_required:
                kwargs["json"] = body
            try:
                request = client.build_request(binding.operation.method, path, **kwargs)
            except (ValueError, TypeError, OverflowError):
                raise _invalid((), "request_serialization") from None
            headers = context.headers(read_only=binding.operation.read_only)
            event_id = headers["X-Event-ID"]
            request.headers.update({**headers, "Authorization": f"Bearer {token}", "Accept": "application/json"})
            sent = True
            async with asyncio.timeout(60):
                response = await client.send(request, follow_redirects=False)
        except ClientError as error:
            return client_error_result(error, event_id=event_id, request_id=request_id)
        except (TimeoutError, httpx.TimeoutException):
            return failed_request(
                event_id=event_id,
                request_id=request_id,
                timeout=True,
                outcome_unknown=sent and not binding.operation.read_only,
            )
        except httpx.RequestError as error:
            return failed_request(
                event_id=event_id,
                request_id=request_id,
                outcome_unknown=sent and not binding.operation.read_only,
                invalid_response=isinstance(error, httpx.DecodingError),
            )
        except Exception:
            # Raw exceptions may contain credentials or caller input.
            return failed_request(
                event_id=event_id,
                request_id=request_id,
                outcome_unknown=sent and not binding.operation.read_only,
            )
        result = response_result(
            response,
            read_only=binding.operation.read_only,
            event_id=event_id,
            request_id=request_id,
        )
        if binding.operation.read_only:
            result = replace(result, retry_after_seconds=retry_after_seconds(response.headers.get("Retry-After")))
        return result
