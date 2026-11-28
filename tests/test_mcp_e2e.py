"""End-to-end through MCP (AC-19, plus MCP-level checks for AC-12, 14, 15, 17).

* stdio tests spawn the real server process (`python -m community_bridge.server`) per identity.
* in-process tests use the SDK's in-memory Client against the same server object.
"""

from __future__ import annotations

import json

import anyio
import pytest
from mcp import Client

from community_bridge.demo import ToolCallError, call, connect_as, run_demo
from community_bridge.server import build_server

EXPECTED_TOOLS = {
    "whoami", "list_participants", "list_funds", "create_assistance_request", "approve_request",
    "reject_request", "record_payment", "get_request", "list_requests", "get_funding_summary",
}


# ------------------------------------------------------------------------------------- stdio

def test_stdio_full_workflow_with_three_identities(db):
    result = anyio.run(run_demo, db, lambda *_: None)
    assert set(result["tools"]) == EXPECTED_TOOLS
    fund = result["summary"]["funds"][0]
    assert (fund["fund_id"], fund["committed"], fund["paid"], fund["available"]) == \
           ("fund_cb_rent", "0.00", "300.00", "9700.00")


@pytest.mark.parametrize("staff_id", [None, "nobody", "cb-inactive"])
def test_stdio_missing_or_unknown_identity_is_rejected(db, staff_id):
    async def main():
        async with connect_as(db, staff_id) as client:
            assert {t.name for t in (await client.list_tools()).tools} == EXPECTED_TOOLS  # discovery ok
            for tool, args in [("whoami", {}), ("list_funds", {}), ("approve_request", {"request_id": "req_x"})]:
                with pytest.raises(ToolCallError) as info:
                    await call(client, tool, args)
                assert info.value.code == "UNAUTHENTICATED"
    anyio.run(main)


# ---------------------------------------------------------------------------------- in-process

def _client_call(db, staff_id, steps):
    """Run (tool, args) steps against an in-process server bound to `staff_id`; return raw results."""
    async def main():
        server = build_server(db, staff_id_provider=lambda: staff_id)
        out = []
        async with Client(server) as client:
            for tool, args in steps:
                out.append(await client.call_tool(tool, args))
        return out
    return anyio.run(main)


def _error(result) -> dict:
    assert result.is_error
    return json.loads(result.content[0].text)["error"]


def test_tools_publish_input_and_output_schemas(db):
    async def main():
        async with Client(build_server(db, staff_id_provider=lambda: "cb-finance")) as client:
            return (await client.list_tools()).tools
    tools = anyio.run(main)
    assert {t.name for t in tools} == EXPECTED_TOOLS
    for t in tools:
        assert t.description and t.input_schema["type"] == "object" and t.output_schema, t.name
        assert "staff_id" not in t.input_schema.get("properties", {})   # identity is never an argument
        assert "role" not in t.input_schema.get("properties", {})
    create = next(t for t in tools if t.name == "create_assistance_request")
    assert create.input_schema["properties"]["amount"]["type"] == "string"


def test_structured_success_and_error_envelope(db):
    ok, forbidden = _client_call(db, "cb-caseworker", [
        ("create_assistance_request", {"participant_id": "par_cb_001", "fund_id": "fund_cb_rent",
                                       "purpose": "RENT", "amount": "12.34"}),
        ("approve_request", {"request_id": "req_whatever"}),
    ])
    assert not ok.is_error and ok.structured_content["request"]["amount_cents"] == 1234
    err = _error(forbidden)
    assert err["code"] == "FORBIDDEN" and err["details"]["required_permission"] == "DECIDE_REQUEST"


def test_extra_identity_arguments_do_not_grant_permissions(db):
    created, = _client_call(db, "cb-caseworker", [
        ("create_assistance_request", {"participant_id": "par_cb_001", "fund_id": "fund_cb_rent",
                                       "purpose": "RENT", "amount": "10.00"})])
    rid = created.structured_content["request"]["request_id"]
    res, = _client_call(db, "cb-caseworker", [
        ("approve_request", {"request_id": rid, "staff_id": "cb-manager", "role": "PROGRAM_MANAGER",
                             "nonprofit_id": "np_community_bridge"})])
    assert _error(res)["code"] == "FORBIDDEN"


def test_invalid_inputs_rejected_at_mcp_boundary(db):
    base = {"participant_id": "par_cb_001", "fund_id": "fund_cb_rent", "purpose": "RENT"}
    results = _client_call(db, "cb-caseworker", [
        ("create_assistance_request", {**base, "amount": 300}),          # JSON number
        ("create_assistance_request", {**base, "amount": "1.999"}),
        ("create_assistance_request", {**base, "amount": "0.00"}),       # passes pattern, fails > 0
        ("create_assistance_request", {**base, "purpose": "VACATION", "amount": "1.00"}),
        ("create_assistance_request", {"fund_id": "fund_cb_rent", "purpose": "RENT", "amount": "1.00"}),
        ("list_requests", {}),
    ])
    *bad, listing = results
    assert all(r.is_error for r in bad)
    assert _error(bad[2])["code"] == "VALIDATION_ERROR"
    assert listing.structured_content["requests"] == []          # nothing was created
