"""Reproducible MCP client demonstration (no language model involved).

    python -m community_bridge.demo            # uses data/demo.db, reset first

Launches the real server over stdio once per fixture identity (identity is fixed per server
process via CB_STAFF_ID, exactly as an MCP client config would do), then:
discover tools -> create (case worker) -> approve (program manager) -> pay (finance) -> summary.
"""

from __future__ import annotations

import argparse
import json
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, AsyncIterator

import anyio
from mcp import Client
from mcp.client.stdio import StdioServerParameters

from .seed import reset_database

SRC_DIR = Path(__file__).resolve().parents[1]


def server_params(db_path: Path, staff_id: str | None) -> StdioServerParameters:
    env = {"CB_DB_PATH": str(db_path), "PYTHONPATH": str(SRC_DIR), "CB_LOG_LEVEL": "WARNING"}
    if staff_id is not None:
        env["CB_STAFF_ID"] = staff_id
    return StdioServerParameters(command=sys.executable, args=["-m", "community_bridge.server"], env=env)


@asynccontextmanager
async def connect_as(db_path: Path, staff_id: str | None) -> AsyncIterator[Client]:
    async with Client(server_params(db_path, staff_id)) as client:
        yield client


class ToolCallError(Exception):
    def __init__(self, payload: dict[str, Any]):
        super().__init__(json.dumps(payload))
        self.payload = payload
        self.code = payload.get("error", {}).get("code")


async def call(client: Client, tool: str, args: dict[str, Any] | None = None) -> dict[str, Any]:
    result = await client.call_tool(tool, args or {})
    if result.is_error:
        text = result.content[0].text if result.content else ""
        try:
            payload = json.loads(text)
        except json.JSONDecodeError:
            payload = {"error": {"code": "SCHEMA_VALIDATION", "message": text}}
        raise ToolCallError(payload)
    return result.structured_content


async def run_demo(db_path: Path, log=print) -> dict[str, Any]:
    async with connect_as(db_path, "cb-caseworker") as cw:
        tools = sorted(t.name for t in (await cw.list_tools()).tools)
        log(f"[discover] {len(tools)} tools: {', '.join(tools)}")
        me = await call(cw, "whoami")
        log(f"[identity] {me['staff_id']} role={me['role']} nonprofit={me['nonprofit_name']}")
        before = await call(cw, "get_funding_summary", {"fund_id": "fund_cb_rent"})
        f = before["funds"][0]
        log(f"[before]   {f['name']}: allocation={f['allocation']} available={f['available']}")
        created = await call(cw, "create_assistance_request", {
            "participant_id": "par_cb_001", "fund_id": "fund_cb_rent", "purpose": "RENT",
            "amount": "300.00", "description": "November rent shortfall", "client_request_id": "demo-001",
        })
        request_id = created["request"]["request_id"]
        log(f"[create]   {request_id} status={created['request']['status']} amount={created['request']['amount']}")

    async with connect_as(db_path, "cb-manager") as pm:
        approved = await call(pm, "approve_request", {"request_id": request_id})
        af = approved["fund"]
        log(f"[approve]  status={approved['request']['status']} committed={af['committed']} available={af['available']}")

    async with connect_as(db_path, "cb-finance") as fin:
        paid = await call(fin, "record_payment", {"request_id": request_id, "payment_reference": "SIM-DEMO-001"})
        log(f"[pay]      status={paid['request']['status']} payment={paid['payment']['payment_id']}")
        try:
            await call(fin, "record_payment", {"request_id": request_id})
        except ToolCallError as exc:
            log(f"[retry]    second payment rejected: {exc.code} "
                f"(existing_payment_id={exc.payload['error']['details'].get('existing_payment_id')})")
        summary = await call(fin, "get_funding_summary", {"fund_id": "fund_cb_rent"})
        sf = summary["funds"][0]
        log(f"[summary]  {sf['name']}: allocation={sf['allocation']} committed={sf['committed']} "
            f"paid={sf['paid']} available={sf['available']}")
    return {"tools": tools, "request_id": request_id, "summary": summary}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--db", default=str(SRC_DIR.parent / "data" / "demo.db"))
    parser.add_argument("--no-reset", action="store_true", help="do not reset the demo database first")
    args = parser.parse_args()
    db_path = Path(args.db)
    if not args.no_reset:
        reset_database(db_path)
        print(f"[setup]    reset demo database {db_path}")
    result = anyio.run(run_demo, db_path)
    print(json.dumps(result["summary"], indent=2))


if __name__ == "__main__":
    main()
