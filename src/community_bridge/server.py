"""MCP tool layer (spec §5). Thin adapter: validate -> call service -> structured result or error.

Run:  CB_STAFF_ID=cb-manager python -m community_bridge.server     (stdio transport)

stdout is reserved for MCP protocol messages; all logging goes to stderr (and CB_LOG_FILE if set).
"""

from __future__ import annotations

import logging
import os
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Annotated, Literal, TypeVar

from mcp.server.mcpserver import MCPServer
from mcp_types import CallToolResult, TextContent, ToolAnnotations
from pydantic import Field

from .db import db_path_from_env
from .errors import DomainError
from .models import (
    CreateRequestResult,
    DecisionResult,
    FundingSummaryResult,
    FundListResult,
    ParticipantListResult,
    PaymentResult,
    RequestListResult,
    RequestResult,
    WhoAmIResult,
)
from .service import AssistanceService, open_service

log = logging.getLogger("community_bridge")
T = TypeVar("T")

IdStr = Annotated[str, Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_.:-]+$")]
AmountStr = Annotated[str, Field(
    pattern=r"^[0-9]{1,7}(\.[0-9]{1,2})?$",
    description='Positive USD amount as a decimal STRING with at most 2 decimals, e.g. "300.00". '
                "JSON numbers are rejected to avoid floating-point error. Max 1000000.00.",
)]

READ_ONLY = ToolAnnotations(read_only_hint=True, destructive_hint=False, idempotent_hint=True,
                            open_world_hint=False)
WRITE = ToolAnnotations(read_only_hint=False, destructive_hint=False, idempotent_hint=False,
                        open_world_hint=False)


def _error_result(exc: DomainError) -> CallToolResult:
    return CallToolResult(content=[TextContent(type="text", text=exc.to_json())], is_error=True)


def configure_logging() -> None:
    handlers: list[logging.Handler] = [logging.StreamHandler(sys.stderr)]  # never stdout
    if os.environ.get("CB_LOG_FILE"):
        handlers.append(logging.FileHandler(os.environ["CB_LOG_FILE"], encoding="utf-8"))
    logging.basicConfig(level=os.environ.get("CB_LOG_LEVEL", "INFO"), handlers=handlers,
                        format="%(asctime)s %(levelname)s %(name)s %(message)s", force=True)


def build_server(db_path: str | os.PathLike[str] | None = None,
                 staff_id_provider: Callable[[], str | None] | None = None) -> MCPServer:
    """Create the MCP server.

    `staff_id_provider` returns the trusted caller identity. Production/stdio reads CB_STAFF_ID from
    the process environment (set by the launcher). It is evaluated on every call; it is never
    derived from tool arguments.
    """
    resolved_db = Path(db_path) if db_path else db_path_from_env()
    get_staff_id = staff_id_provider or (lambda: os.environ.get("CB_STAFF_ID"))

    mcp = MCPServer(
        name="community-bridge-assistance",
        version="1.0.0",
        instructions=(
            "Emergency assistance funding for a nonprofit. The caller's identity, role and nonprofit "
            "are fixed by server configuration; call `whoami` to see them. Workflow: case worker "
            "creates a request (PENDING) -> program manager approves (reserves funds) or rejects -> "
            "finance records payment (PAID). Amounts are USD decimal strings like \"300.00\". "
            "Errors are returned as JSON {\"error\": {\"code\", \"message\", \"details\"}}."
        ),
    )

    def run(tool: str, fn: Callable[[AssistanceService], T]) -> T:
        """Execute one tool call. Business errors become `isError` results whose text is exactly
        the JSON error envelope (a returned CallToolResult is passed through by the SDK unchanged,
        whereas a raised ToolError would get an "Error executing tool ..." prefix)."""
        staff_id = get_staff_id()
        try:
            with open_service(resolved_db, staff_id) as svc:
                result = fn(svc)
            log.info("tool=%s staff=%s outcome=ok", tool, staff_id)
            return result
        except DomainError as exc:
            log.info("tool=%s staff=%s outcome=%s msg=%r", tool, staff_id, exc.code, exc.message)
            return _error_result(exc)  # type: ignore[return-value]
        except Exception:
            log.exception("tool=%s staff=%s outcome=INTERNAL_ERROR", tool, staff_id)
            return _error_result(DomainError("INTERNAL_ERROR", "internal error; no changes were made"))  # type: ignore[return-value]

    @mcp.tool(annotations=READ_ONLY)
    def whoami() -> WhoAmIResult:
        """Return the caller's staff identity, role, nonprofit and permissions (set by server configuration)."""
        return run("whoami", lambda s: s.whoami())

    @mcp.tool(annotations=READ_ONLY)
    def list_participants(
        search: Annotated[str | None, Field(max_length=100, description="Case-insensitive name substring")] = None,
    ) -> ParticipantListResult:
        """List participants of the caller's nonprofit, optionally filtered by name. Any staff role."""
        return run("list_participants", lambda s: s.list_participants(search))

    @mcp.tool(annotations=READ_ONLY)
    def list_funds() -> FundListResult:
        """List the caller's nonprofit funds with allocation, committed, paid, available and pending amounts. Any staff role."""
        return run("list_funds", lambda s: s.list_funds())

    @mcp.tool(annotations=WRITE)
    def create_assistance_request(
        participant_id: Annotated[IdStr, Field(description="Existing active participant, e.g. par_cb_001")],
        fund_id: Annotated[IdStr, Field(description="Fund to draw from, e.g. fund_cb_rent")],
        purpose: Annotated[Literal["RENT", "UTILITIES", "TRANSPORTATION", "OTHER"], Field(description="Expense category")],
        amount: AmountStr,
        description: Annotated[str | None, Field(max_length=500, description="Free-text details; required when purpose is OTHER")] = None,
        client_request_id: Annotated[IdStr | None, Field(description="Optional idempotency key. Retrying with the same key and payload returns the original request instead of creating a duplicate.")] = None,
    ) -> CreateRequestResult:
        """Submit an assistance request (status PENDING). Does NOT reserve funds. Role: CASE_WORKER."""
        return run("create_assistance_request", lambda s: s.create_request(
            participant_id, fund_id, purpose, amount, description, client_request_id))

    @mcp.tool(annotations=WRITE)
    def approve_request(request_id: IdStr) -> DecisionResult:
        """Approve a PENDING request, atomically reserving its full amount from its fund. Fails with INSUFFICIENT_FUNDS if available < amount, or INVALID_TRANSITION if not PENDING. Role: PROGRAM_MANAGER."""
        return run("approve_request", lambda s: s.approve_request(request_id))

    @mcp.tool(annotations=WRITE)
    def reject_request(
        request_id: IdStr,
        reason: Annotated[str, Field(min_length=1, max_length=500, description="Why the request was rejected")],
    ) -> DecisionResult:
        """Reject a PENDING request. Funding is unchanged. Role: PROGRAM_MANAGER."""
        return run("reject_request", lambda s: s.reject_request(request_id, reason))

    @mcp.tool(annotations=WRITE)
    def record_payment(
        request_id: IdStr,
        payment_reference: Annotated[str | None, Field(max_length=100, description="Optional simulated payment reference")] = None,
    ) -> PaymentResult:
        """Record the (simulated) payment of an APPROVED request for its full amount, moving it from committed to paid; available is unchanged. Succeeds only once per request: a retry returns INVALID_TRANSITION with details.existing_payment_id. Role: FINANCE."""
        return run("record_payment", lambda s: s.record_payment(request_id, payment_reference))

    @mcp.tool(annotations=READ_ONLY)
    def get_request(request_id: IdStr) -> RequestResult:
        """Get one assistance request (including payment details, if paid). Any staff role."""
        return run("get_request", lambda s: s.get_request(request_id))

    @mcp.tool(annotations=READ_ONLY)
    def list_requests(
        status: Literal["PENDING", "APPROVED", "REJECTED", "PAID"] | None = None,
        fund_id: IdStr | None = None,
        participant_id: IdStr | None = None,
        limit: Annotated[int, Field(ge=1, le=200)] = 50,
    ) -> RequestListResult:
        """List the nonprofit's assistance requests, newest first, with optional filters. Any staff role."""
        return run("list_requests", lambda s: s.list_requests(status, fund_id, participant_id, limit))

    @mcp.tool(annotations=READ_ONLY)
    def get_funding_summary(fund_id: IdStr | None = None) -> FundingSummaryResult:
        """Funding summary per fund plus nonprofit totals. available = allocation - committed - paid; pending_requested is not reserved. Any staff role."""
        return run("get_funding_summary", lambda s: s.get_funding_summary(fund_id))

    return mcp


def main() -> None:
    configure_logging()
    db_path = db_path_from_env()
    if not db_path.exists():
        log.error("database %s not found; run `python -m community_bridge.seed` first", db_path)
        sys.exit(2)
    if not os.environ.get("CB_STAFF_ID"):
        log.warning("CB_STAFF_ID is not set; every tool call will fail with UNAUTHENTICATED")
    log.info("starting MCP server (stdio) db=%s staff=%s", db_path, os.environ.get("CB_STAFF_ID"))
    build_server(db_path).run("stdio")


if __name__ == "__main__":
    main()
