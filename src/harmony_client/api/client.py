"""Authenticated HTTP boundary for the selected provisioning REST operations.

    async with ProvisioningClient(profile, session_provider) as client:
        response = await client.request("get_agent", {"agent_id": agent_id})

This private transport returns HTTPX responses. Shared response/error mapping
and invocation correlation are introduced by Phase 2, commit 2. No dispatcher
exposes these private operation names to an MCP host or CLI user.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from copy import deepcopy
from types import TracebackType
from typing import Any
from urllib.parse import quote, unquote

import httpx
from jsonschema import Draft202012Validator, FormatChecker

from harmony_client.api.catalog import load_catalog
from harmony_client.auth.session import SessionProvider
from harmony_client.config import Profile
from harmony_client.contracts.schema import OperationBinding
from harmony_client.results import ClientError, ErrorCode, JsonValue, ValidationIssue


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
        # The public HTTP gateway introduces a decoding hop. Validate both
        # the original identifier and percent-decoded forms before encoding
        # it as a single parameter, so encoded traversal cannot bypass checks.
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
    """One async HTTP client for one profile and one application lifecycle.

    A session is acquired before every request so its provider can refresh it.
    Tokens are not retained as global client headers. The provider is the auth
    boundary; this adapter neither performs login nor accepts a caller token.
    """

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

    async def request(self, name: str, arguments: Mapping[str, JsonValue]) -> httpx.Response:
        """Send exactly one selected REST request with a current user session.

        Snapshot and validate inputs before requesting credentials. API headers,
        tenant/account identity, and arbitrary URLs are never argument fields.
        Preserve omitted body values versus explicitly supplied nulls and lists.
        HTTP errors and transport exceptions are not retried here.
        """
        client = self._client
        if client is None or client.is_closed:
            raise RuntimeError("Use the provisioning client inside its async context.")
        binding = self._bindings.get(name)
        if binding is None:
            raise ClientError(ErrorCode.UNKNOWN_TOOL, "Unknown provisioning operation.")
        supplied = deepcopy(dict(arguments))
        issues = tuple(
            ValidationIssue(tuple(error.absolute_path), str(error.validator))
            for error in self._validators[name].iter_errors(supplied)
        )
        if issues:
            raise ClientError(ErrorCode.INVALID_ARGUMENTS, "Invalid provisioning operation arguments.", issues=issues)
        path = _request_path(binding, supplied)
        query = _query_parameters(binding, supplied)
        body = {key: supplied[key] for key in binding.body_parameters if key in supplied}

        session = await self._sessions.get_session(self._profile)
        if session.profile != self._profile:
            raise ClientError(ErrorCode.AUTHENTICATION_REQUIRED, "The available session belongs to another profile.")
        token = session.access_token
        if not isinstance(token, str) or not token or any(ord(char) < 33 or ord(char) > 126 for char in token):
            raise ClientError(
                ErrorCode.AUTHENTICATION_REQUIRED, "The session provider returned an invalid access token."
            )
        kwargs: dict[str, Any] = {
            "params": query,
            "headers": {"Authorization": f"Bearer {token}", "Accept": "application/json"},
        }
        if body or binding.body_required:
            kwargs["json"] = body
        async with asyncio.timeout(60):
            return await client.request(binding.operation.method, path, **kwargs)
