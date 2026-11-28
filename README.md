# Community Bridge — Emergency Assistance Funding MCP Server

A headless MCP server (Python, official `mcp` SDK, SQLite). Case workers submit assistance requests,
program managers approve or reject them, finance staff record simulated payments, and every staff
role can read requests and funding summaries. All of this is scoped to the caller's nonprofit.

| Document | Purpose |
|---|---|
| [docs/SPEC.md](docs/SPEC.md) | Specification: requirements, state machine, data model, MCP interface, permissions, acceptance criteria, plan, production security, open questions, **revision log** |
| [docs/SPEC_v1_initial.md](docs/SPEC_v1_initial.md) | Frozen copy of the spec as written before implementation |
| [docs/TRACEABILITY.md](docs/TRACEABILITY.md) | Requirement → code → test mapping |
| [docs/AI_WORKFLOW.md](docs/AI_WORKFLOW.md) | AI-assisted workflow evidence (3 examples, including corrections) |
| [docs/test-output.txt](docs/test-output.txt) | Output of the last full test run |

## Setup, run, test (exact commands)

Requires Python 3.11+. The commands below use Windows paths; on macOS/Linux use `.venv/bin/python`.

```bash
python -m venv .venv
.venv/Scripts/python -m pip install -r requirements.lock      # pinned, full lock (or requirements.txt = direct pins)
.venv/Scripts/python -m pip install -e .                      # installs the community_bridge package

# Setup / reset (separate from startup; repeatable; recreates schema + synthetic seed data)
.venv/Scripts/python -m community_bridge.seed                 # -> data/community_bridge.db  (or --db PATH / CB_DB_PATH)

# Run the server over stdio as one fixture identity
CB_STAFF_ID=cb-manager .venv/Scripts/python -m community_bridge.server
#   PowerShell: $env:CB_STAFF_ID="cb-manager"; .venv\Scripts\python -m community_bridge.server

# Tests (unit + service + concurrency + DB-integrity + MCP end-to-end over stdio)
.venv/Scripts/python -m pytest

# Reproducible MCP client demo (no LLM): discover tools -> create -> approve -> pay -> summary
.venv/Scripts/python -m community_bridge.demo                 # resets and uses data/demo.db
```

Environment: `CB_STAFF_ID` (caller identity, **required**), `CB_DB_PATH` (default `data/community_bridge.db`),
`CB_LOG_LEVEL`, `CB_LOG_FILE`. Logs go to stderr or the log file only; stdout carries only the MCP protocol.
To use it from an MCP client such as Claude Desktop, see [examples/mcp_client_config.json](examples/mcp_client_config.json).
That file defines one server entry per identity, because a server process's identity is fixed by its launcher.

**Fixture identities** (seeded): `cb-caseworker`, `cb-manager`, `cb-finance` (Community Bridge),
`ho-caseworker`, `ho-manager`, `ho-finance` (Harbor Outreach), and `cb-inactive` (deactivated, for tests).
Funds: `fund_cb_rent` $10,000, `fund_cb_utility` $5,000, `fund_cb_transit` $500, `fund_ho_housing` $8,000,
`fund_ho_general` $2,500. Participants: `par_cb_001`…`004` (004 is inactive), `par_ho_001`…`002`.

**Demo output** (actual):
```
[discover] 10 tools: approve_request, create_assistance_request, get_funding_summary, get_request, list_funds, list_participants, list_requests, record_payment, reject_request, whoami
[identity] cb-caseworker role=CASE_WORKER nonprofit=Community Bridge
[before]   Emergency Rent Fund: allocation=10000.00 available=10000.00
[create]   req_d3766b2a36c64f13 status=PENDING amount=300.00
[approve]  status=APPROVED committed=300.00 available=9700.00
[pay]      status=PAID payment=pay_af4eddd0f91148ed
[retry]    second payment rejected: INVALID_TRANSITION (existing_payment_id=pay_af4eddd0f91148ed)
[summary]  Emergency Rent Fund: allocation=10000.00 committed=0.00 paid=300.00 available=9700.00
```

## Architecture

```
MCP client ──stdio──► server.py   (tool schemas, identity from CB_STAFF_ID, JSON error envelope, logging→stderr)
                         │
                         ▼
                      service.py  (business rules; check order: identity→role→validation→tenant lookup→state→funds)
                         │  one connection per call; every write = one BEGIN IMMEDIATE transaction
                         ▼
                      SQLite      (integer cents; CHECK/UNIQUE constraints; triggers as a second line of defense)
```
`auth.py` holds identity resolution and the role → permission matrix. `money.py` converts between
strings and integer cents. `seed.py` is the reset command. `demo.py` is the MCP client.

## Key design decisions

- **Money:** amounts come in as decimal *strings* (`"300.00"`) and are stored as INTEGER cents. JSON
  numbers are rejected to avoid binary floating-point error. Outputs carry both `amount_cents` and `"300.00"`.
- **Balances are derived, not stored:** committed = Σ APPROVED, paid = Σ payments,
  available = allocation − committed − paid. There are no counters that could drift from the rows behind them.
- **Competing approvals:** approval runs in `BEGIN IMMEDIATE`, which takes SQLite's write lock *before*
  reading the balance. Concurrent approvers therefore queue up (30 s busy timeout), and each one sees the
  previous one's reservation. Two further safeguards back this up: the status update is conditional
  (`WHERE status='PENDING'`), and a DB trigger aborts any approval that exceeds the available balance,
  even one made by code that bypasses the service.
  *Verification:* `tests/test_concurrency.py` uses a barrier to release 10 threads at once, each with its
  own connection, racing $100 approvals against the $500 fund. Exactly 5 succeed and 5 get
  `INSUFFICIENT_FUNDS`. The file also races 8 approvals of the same request and 8 retries of the same
  payment; exactly 1 succeeds in each. All three races passed 25 of 25 rounds. A mutation check
  (deferred `BEGIN`) made the test fail, which shows the test actually detects a broken lock
  (see AI_WORKFLOW §3).
- **Retries:** approving or paying a request a second time returns `INVALID_TRANSITION` and changes
  nothing. A payment retry also returns `existing_payment_id`, so a client that timed out can confirm
  the first attempt went through. `UNIQUE(payments.request_id)` makes a double payment impossible in
  storage. Create accepts an optional `client_request_id` idempotency key.
- **Identity and tenancy:** identity comes only from the launcher's `CB_STAFF_ID` and is re-resolved
  from the DB on every call (so deactivation takes effect immediately). No tool has an
  identity/role/nonprofit parameter. Every query filters on the caller's `nonprofit_id`, and another
  nonprofit's records return `NOT_FOUND`, so their existence is not revealed.
- **Failures leave state unchanged:** each write is a single transaction. Tests snapshot every business
  row before and after each failed action and assert the two are identical.

## Test results (actual, last run)
`94 passed` (`docs/test-output.txt`). Breakdown: money 34, workflow 16, permissions 16 (incl. parametrized),
concurrency 15, DB integrity 5, MCP end-to-end 8 (3 spawn the real stdio server).
The concurrency file was also run 4 more times (15/15 each time).
**Not run / not covered:** no cross-OS runs (Windows 11 only); no load or performance tests; no test
covers several *server processes* approving concurrently against one DB file. The same locking applies
there, but the concurrency tests use threads.

## Assumptions, limitations, next priorities
Assumptions and open business questions: SPEC §10–11. Main ones: a staff member has exactly one role
and one nonprofit; funds have no grant periods; rejection requires a reason; `OTHER` purpose requires a
description; per-request sanity cap of $1,000,000.

**Limitations:** the identity of each stdio server process is fixed (one client entry per identity); SDK
argument-schema errors return plain text rather than the JSON envelope (SPEC rev 1.2); there is no
audit-event table beyond the `created_by`/`decided_by`/`recorded_by` columns; no pagination cursor
(`limit` only); no HTTP transport or OAuth (production design in SPEC §9).

**Next priorities:** (1) an append-only audit log of every attempted action, including denials;
(2) Streamable HTTP transport with OAuth resource-server token validation (SPEC §9);
(3) cursor pagination and date filters; (4) resolve the open questions (approval thresholds, fund periods).

## Time spent
_Fill in the actual active time before submitting (the brief asks for real time spent)._
