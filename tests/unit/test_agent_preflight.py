"""Read-only onboarding checks and authorization before any API dispatch."""

import json
from dataclasses import replace
from pathlib import Path

import httpx
import pytest

from harmony_client.operations import agents
from harmony_client.results import ClientError, ErrorCode, ResultStatus

from .helpers import AGENT_ID, SKILL_ID, make_context

EXAMPLES = Path(__file__).parents[2] / "examples"


def definition(reuse=False):
    return json.loads((EXAMPLES / ("reuse-existing-resources.json" if reuse else "jenny.json")).read_text())


def reply(request):
    if request.url.path.endswith("/agents/types"):
        return httpx.Response(
            200,
            json={
                "agent_types": [
                    {"agent_type": "FAQ", "required_variables": ["agent_role", "business_name", "business_description"]}
                ]
            },
        )
    if request.url.path.endswith("/integration-config/validate"):
        return httpx.Response(
            200, json={"valid": True, "errors": [], "integration_config": {"token": "private-configuration"}}
        )
    if "/skills/" in request.url.path:
        return httpx.Response(
            200,
            json={
                "id": request.url.path.rsplit("/", 1)[1],
                "skill_type": "LEAD_QUALIFICATION",
                "status": "ready",
                "integration_config": {"token": "private-configuration"},
            },
        )
    return httpx.Response(200, json={"id": request.url.path.rsplit("/", 1)[1], "status": "ready"})


@pytest.mark.parametrize("reuse", [False, True])
async def test_valid_preflight_uses_only_read_operations_and_keeps_input_out_of_results(reuse):
    requests = []

    def handler(request):
        requests.append(request)
        return reply(request)

    client, context, sessions = make_context(handler)
    async with client:
        result = await context.preflight_agent_definition(definition(reuse))
    assert isinstance(result.data, dict)
    assert result.ok and result.data["valid"] is True and result.configuration_submitted is False
    assert sessions.calls == len(requests) + 1 and len(requests) == 3
    assert all(
        r.method == "GET" or (r.method == "POST" and r.url.path.endswith("/integration-config/validate"))
        for r in requests
    )
    assert "private-configuration" not in json.dumps(result.as_dict())
    assert len(result.steps) == len(requests) and result.data["limitations"]
    if not reuse:
        assert all(json.loads(r.content)["integration_config"]["schema_version"] == 1 for r in requests[1:])


@pytest.mark.parametrize("permissions", [set(), {"harmony:read"}, {"harmony:write"}, {"harmony:admin"}])
async def test_complete_preflight_requires_read_and_write_before_dispatch(permissions):
    def unexpected(request):
        pytest.fail("Insufficient permissions must prevent API dispatch.")

    client, context, sessions = make_context(unexpected)
    sessions.principal = replace(sessions.principal, permissions=frozenset(permissions))
    async with client:
        result = await context.preflight_agent_definition(definition())
    assert result.error is not None
    assert not result.ok and result.status_code == 403 and result.error.code == ErrorCode.INSUFFICIENT_PERMISSIONS
    assert sessions.calls == 1 and not result.steps


async def test_primitive_creation_retains_write_only_permission_and_original_body():
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(202, json={"resource_id": AGENT_ID})

    client, context, sessions = make_context(handler)
    sessions.principal = replace(sessions.principal, permissions=frozenset({"harmony:write"}))
    supplied = definition()["agent"]
    async with client:
        result = await agents.create_agent(context, supplied)
    assert result.ok and len(requests) == 1 and json.loads(requests[0].content) == supplied


async def test_invalid_structure_never_acquires_a_session():
    client, context, sessions = make_context(lambda r: pytest.fail("No request expected."))
    async with client:
        result = await context.preflight_agent_definition({"schema_version": 2})
    assert not result.ok and result.status_code == 422 and sessions.calls == 0


@pytest.mark.parametrize(
    "case",
    [
        "validation",
        "invalid_validation",
        "missing_reference",
        "forbidden_reference",
        "wrong_id",
        "pending",
        "failed",
        "unsupported_skill",
        "required_variables",
        "metadata",
        "revoked",
        "timeout",
    ],
)
async def test_failed_or_pending_checks_stop_with_no_writes_or_raw_details(case):
    requests = []
    supplied = definition(
        reuse=case in {"missing_reference", "forbidden_reference", "wrong_id", "pending", "failed", "unsupported_skill"}
    )
    if case == "required_variables":
        supplied["agent"]["variables"] = {}

    def handler(request):
        requests.append(request)
        if case == "metadata" and len(requests) == 1:
            return httpx.Response(200, json={"unexpected": "private-detail"})
        if case == "timeout":
            raise httpx.ReadTimeout("private-detail", request=request)
        if len(requests) == 1:
            return reply(request)
        if case == "validation":
            return httpx.Response(
                200,
                json={
                    "valid": False,
                    "errors": [{"message": "private-detail"}],
                    "integration_config": {"secret": "private-detail"},
                },
            )
        if case == "invalid_validation":
            return httpx.Response(200, json={"valid": "yes"})
        if case == "missing_reference":
            return httpx.Response(404, json={"detail": "private-detail"})
        if case == "forbidden_reference":
            return httpx.Response(403, json={"detail": "private-detail"})
        data = {"id": request.url.path.rsplit("/", 1)[1], "skill_type": "LEAD_QUALIFICATION", "status": "ready"}
        if case == "wrong_id":
            data["id"] = SKILL_ID
        if case == "pending":
            data["status"] = "pending"
        if case == "failed":
            data["status"] = "failed"
        if case == "unsupported_skill":
            data["skill_type"] = "UNKNOWN"
        return httpx.Response(200, json=data)

    client, context, sessions = make_context(handler)
    if case == "revoked":
        original = sessions.get_session

        async def rotating(profile):
            if sessions.calls >= 2:
                raise ClientError(ErrorCode.AUTHENTICATION_REQUIRED, "Sign in again.")
            return await original(profile)

        sessions.get_session = rotating
    async with client:
        result = await context.preflight_agent_definition(supplied)
    assert not result.ok and result.configuration_submitted is False and not result.has_unknown_outcome
    assert result.status == (ResultStatus.INCOMPLETE if case == "pending" else ResultStatus.FAILED)
    assert len(requests) <= 2 and "private-detail" not in json.dumps(result.as_dict())
    assert all(r.method == "GET" or r.url.path.endswith("/integration-config/validate") for r in requests)
    if case == "pending":
        assert result.pending is True
    if case == "validation":
        assert result.error is not None
        assert result.error.issues[0].path == ("skills", 0, "create", "integration_config")
