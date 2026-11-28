# Emergency Assistance Funding — MCP Server Specification

| | |
|---|---|
| Status | **v1.0 — initial specification, written before implementation** (revisions: see §12) |
| Scope | Headless MCP server (stdio), local persistence, fixture identities |
| Stack | Python 3.11, official `mcp` SDK 2.x (`MCPServer`), SQLite (stdlib), pytest |

---

## 1. Context, goals, non-goals

Community Bridge (and other nonprofits on the same server) track emergency-assistance requests and
grant-fund usage in spreadsheets. This server exposes that workflow as MCP tools so AI assistants
and MCP clients can drive it safely.

**Users (staff roles, each belonging to exactly one nonprofit)**

| Role | Code | Can |
|---|---|---|
| Case worker | `CASE_WORKER` | read; create requests |
| Program manager | `PROGRAM_MANAGER` | read; approve / reject requests |
| Finance staff | `FINANCE` | read; record payments |

**Goals**
- G1 Correct, auditable money movement: committed / paid / available always reconcile.
- G2 No overspending, no duplicate financial effects, even under concurrency and client retries.
- G3 Strict tenant isolation and role enforcement decided only by server-side identity.
- G4 Discoverable, self-describing tools with validated inputs and structured outputs.

**Non-goals (out of scope)**: UI; real payments/banking; OAuth implementation; remote hosting;
MCP resources/prompts; participant intake; grant applications; partial payments, cancellations,
refunds, payment failures; editing requests; multi-currency; fund administration (creating or
changing allocations happens only through seed data).

## 2. Requirements

### 2.1 Functional
| ID | Requirement |
|---|---|
| FR-1 | Staff can look up participants of their own nonprofit (list, optional name search). |
| FR-2 | Staff can look up funds of their own nonprofit, including current balances. |
| FR-3 | Case workers can submit an assistance request for an existing, active participant with purpose, amount (USD) and fund. New requests are `PENDING` and reserve no money. |
| FR-4 | Program managers can approve a `PENDING` request; approval atomically reserves the full amount against the request's fund if, and only if, available ≥ amount. |
| FR-5 | Program managers can reject a `PENDING` request with a reason; funding is unchanged. |
| FR-6 | Finance staff can record one simulated payment for the full amount of an `APPROVED` request; it moves the amount from committed to paid; available is unchanged. |
| FR-7 | Staff can retrieve a single request (with payment, if any) and list requests filtered by status / fund / participant. |
| FR-8 | Staff can retrieve funding summaries (per fund and nonprofit total): allocation, committed, paid, available, pending-requested. |
| FR-9 | Staff can ask the server who they are (identity, role, nonprofit) — helps clients explain denials. |

### 2.2 Business rules / non-functional
| ID | Requirement |
|---|---|
| BR-1 | States and transitions exactly as §3.1; anything else is rejected. |
| BR-2 | Requests are immutable after submission except for status/decision/payment fields. |
| BR-3 | Money is exact integer cents in USD; amounts must be > 0 and ≤ $1,000,000.00; ≤ 2 decimal places. |
| BR-4 | Competing approvals cannot overspend a fund (atomic check-and-reserve). |
| BR-5 | Retries never duplicate financial effects: second approve/reject/pay of the same request fails with no state change; create supports an idempotency key. |
| BR-6 | Any invalid, unauthorized or failed action leaves business state unchanged (all-or-nothing transactions). |
| SEC-1 | Caller identity comes only from trusted server configuration (`CB_STAFF_ID`), never from tool arguments, prompts or stored text. |
| SEC-2 | Missing, unknown or inactive identity → every tool call fails `UNAUTHENTICATED`. |
| SEC-3 | Role permissions per §6; violations → `FORBIDDEN`. |
| SEC-4 | All reads and writes are scoped to the caller's nonprofit; other nonprofits' records behave as non-existent (`NOT_FOUND`). |
| OPS-1 | Persistent local SQLite storage; path via `CB_DB_PATH`. |
| OPS-2 | Separate, repeatable `reset` command that recreates schema + synthetic seed data (2 nonprofits). Normal startup never seeds or deletes data. |
| OPS-3 | stdio transport; stdout carries only MCP protocol; logs go to stderr (and optional `CB_LOG_FILE`). |
| OPS-4 | Pinned dependencies. |

## 3. Business behavior

### 3.1 Request state machine
```
            approve (PM, funds sufficient)          record_payment (FINANCE)
PENDING ─────────────────────────────────► APPROVED ─────────────────────────► PAID
   │
   └──── reject (PM, reason) ────────────► REJECTED
```
`REJECTED` and `PAID` are terminal. Any other transition → `INVALID_TRANSITION`
(error details include `current_status`).

### 3.2 Budget calculations (per fund, all integer cents)
```
committed  = Σ amount of requests in APPROVED
paid       = Σ amount of payments (== Σ amount of requests in PAID)
available  = allocation − committed − paid
pending    = Σ amount of requests in PENDING   (informational, NOT reserved)
```
Invariant: `0 ≤ available` and `committed + paid ≤ allocation` at all times.
Balances are **derived** from request/payment rows (single source of truth; no counters that can drift).

Worked example (from the brief): fund allocation 10,000.00.
approve 300.00 → committed 300.00, paid 0.00, available 9,700.00.
pay it → committed 0.00, paid 300.00, available 9,700.00.

### 3.3 Approval atomicity (BR-4)
Approve runs in a single SQLite `BEGIN IMMEDIATE` transaction (takes the database write lock before
reading), so the read of `available`, the comparison and the status update cannot interleave with
another writer. Defense in depth: a database trigger aborts any `PENDING→APPROVED` update whose
amount exceeds the fund's available balance, and the status update is conditional
(`WHERE status='PENDING'`). Concurrent approvers therefore serialize; the loser sees either
`INVALID_TRANSITION` (same request) or `INSUFFICIENT_FUNDS` (different request, fund exhausted).

### 3.4 Validation (performed after authentication + authorization)
- `amount`: JSON **string** matching `^[0-9]{1,7}(\.[0-9]{1,2})?$`, value > 0, ≤ 1,000,000.00.
  Strings avoid binary floating-point; JSON numbers are rejected.
- `purpose`: one of `RENT`, `UTILITIES`, `TRANSPORTATION`, `OTHER`.
- `description`: optional, ≤ 500 chars; **required** when purpose is `OTHER`.
- `reason` (reject): required, 1–500 chars after trimming.
- `payment_reference`: optional, ≤ 100 chars.
- IDs: non-empty strings ≤ 64 chars. Participant must be active and in caller's nonprofit; fund must be in caller's nonprofit.
- Free text is stored and returned verbatim as data; it is never interpreted.

### 3.5 Retry / idempotency behavior (BR-5)
| Operation | Retry outcome |
|---|---|
| `create_assistance_request` with `client_request_id` | Same key + identical payload → original request returned, `replayed: true`, nothing created. Same key + different payload → `IDEMPOTENCY_CONFLICT`. Key scope: (nonprofit, creating staff). Without a key every call creates a new request. |
| `approve_request` / `reject_request` on an already-decided request | `INVALID_TRANSITION`, `details.current_status`; no change. |
| `record_payment` on a `PAID` request | `INVALID_TRANSITION` with `details.current_status = "PAID"` and `details.existing_payment_id`, so a client that timed out can confirm the first attempt succeeded. A `UNIQUE(request_id)` constraint on payments makes a second payment impossible at the storage layer. |

### 3.6 Check order (determines which error wins)
1. Identity (`UNAUTHENTICATED`) → 2. Role (`FORBIDDEN`) → 3. Input schema/format (`VALIDATION_ERROR`)
→ 4. Tenant-scoped lookup (`NOT_FOUND`) → 5. State (`INVALID_TRANSITION`) → 6. Funds (`INSUFFICIENT_FUNDS`).

## 4. Data model

```
nonprofits (id PK, name)
staff (id PK, nonprofit_id FK, display_name, role ∈ {CASE_WORKER, PROGRAM_MANAGER, FINANCE}, active)
participants (id PK, nonprofit_id FK, display_name, active)
funds (id PK, nonprofit_id FK, name, allocation_cents ≥ 0, currency = 'USD')
assistance_requests (
  id PK, nonprofit_id FK, participant_id FK, fund_id FK, purpose, description,
  amount_cents > 0, status ∈ {PENDING, APPROVED, REJECTED, PAID},
  created_by FK staff, created_at, client_request_id NULL,
  decided_by NULL, decided_at NULL, rejection_reason NULL,
  UNIQUE (nonprofit_id, created_by, client_request_id))
payments (id PK, request_id FK UNIQUE, nonprofit_id FK, amount_cents > 0,
          reference NULL, recorded_by FK staff, recorded_at)
```
- **Ownership**: every row except `nonprofits` carries `nonprofit_id`; a request's participant and
  fund must have the request's `nonprofit_id` (service check + insert trigger).
- **Money**: `INTEGER` cents everywhere; parsing and formatting are string ↔ int with no floats.
  Outputs return both `*_cents` (integer) and a formatted decimal string (e.g. `"9700.00"`).
- **Integrity triggers** (defense in depth, so a bug in the service layer cannot corrupt money):
  illegal status transitions, edits to immutable request fields, approval beyond available funds,
  and payments for a non-`APPROVED` request or a different amount are all aborted by SQLite.
- Timestamps: ISO-8601 UTC strings. IDs: prefixed opaque strings (`req_…`, `pay_…`).

## 5. MCP interface

All tools take **no identity argument**. Success → `structuredContent` matching the tool's output
schema (also serialized as text). Failure → `isError: true` with text content
`{"error": {"code": ..., "message": ..., "details": {...}}}`.

| Tool | Role | Input | Output | Side effects |
|---|---|---|---|---|
| `whoami` | any | – | `{staff_id, display_name, role, nonprofit_id, nonprofit_name, permissions[]}` | none |
| `list_participants` | any | `search?` (≤100) | `{participants: [{participant_id, display_name, active}]}` | none |
| `list_funds` | any | – | `{funds: [FundSummary]}` | none |
| `create_assistance_request` | CASE_WORKER | `participant_id, fund_id, purpose, amount, description?, client_request_id?` | `{request: Request, replayed: bool}` | inserts PENDING request; no money moved |
| `approve_request` | PROGRAM_MANAGER | `request_id` | `{request: Request, fund: FundSummary}` | PENDING→APPROVED; reserves amount |
| `reject_request` | PROGRAM_MANAGER | `request_id, reason` | `{request: Request, fund: FundSummary}` | PENDING→REJECTED; no money moved |
| `record_payment` | FINANCE | `request_id, payment_reference?` | `{request: Request, payment: Payment, fund: FundSummary}` | inserts payment; APPROVED→PAID; committed→paid |
| `get_request` | any | `request_id` | `{request: Request}` | none |
| `list_requests` | any | `status?, fund_id?, participant_id?, limit (1–200, default 50)` | `{requests: [Request]}` newest first | none |
| `get_funding_summary` | any | `fund_id?` | `{nonprofit_id, currency, totals: Totals, funds: [FundSummary]}` | none |

Shapes:
```
Money       = {cents: int, amount: "1234.56"}   (flattened as <name>_cents / <name> fields below)
FundSummary = {fund_id, name, currency, allocation, allocation_cents, committed, committed_cents,
               paid, paid_cents, available, available_cents, pending_requested, pending_requested_cents}
Request     = {request_id, participant_id, participant_name, fund_id, fund_name, purpose, description,
               amount, amount_cents, currency, status, created_by, created_at, client_request_id,
               decided_by, decided_at, rejection_reason, payment: Payment|null}
Payment     = {payment_id, amount, amount_cents, reference, recorded_by, recorded_at}
```

**Error codes**: `UNAUTHENTICATED`, `FORBIDDEN`, `VALIDATION_ERROR`, `NOT_FOUND`,
`INVALID_TRANSITION`, `INSUFFICIENT_FUNDS` (details: `available_cents`, `requested_cents`),
`IDEMPOTENCY_CONFLICT`, `INTERNAL_ERROR` (no internals leaked; logged to stderr).
Tool-argument type errors caught by the SDK's schema validation are also returned as `isError` results.

## 6. Permissions

| Tool | CASE_WORKER | PROGRAM_MANAGER | FINANCE |
|---|:-:|:-:|:-:|
| read tools (`whoami`, `list_*`, `get_*`) | ✓ | ✓ | ✓ |
| `create_assistance_request` | ✓ | | |
| `approve_request`, `reject_request` | | ✓ | |
| `record_payment` | | | ✓ |

- **Caller identity**: the launcher sets `CB_STAFF_ID` in the server process environment. On *every*
  tool call the server re-loads that staff row from the database (so deactivation is immediate) and
  derives role + nonprofit. No tool accepts a staff/role/nonprofit argument; extra arguments cannot
  add permissions.
- **Nonprofit boundary**: every query includes `nonprofit_id = caller.nonprofit_id`. Cross-tenant IDs
  return `NOT_FOUND` (not `FORBIDDEN`) to avoid confirming existence.
- Role checks happen before lookups, so unauthorized callers cannot probe IDs.

## 7. Acceptance criteria (Given seed data; ✓ = must be automated)

| # | Scenario | Expected |
|---|---|---|
| AC-1 ✓ | CW creates 300.00 RENT request on 10,000.00 fund | `PENDING`; fund available still 10,000.00, pending_requested 300.00 |
| AC-2 ✓ | PM approves it | `APPROVED`; committed 300.00, available 9,700.00 |
| AC-3 ✓ | FIN pays it | `PAID`; paid 300.00, committed 0.00, available 9,700.00 |
| AC-4 ✓ | PM rejects a pending request | `REJECTED` with reason; balances unchanged |
| AC-5 ✓ | Approve 600.00 when available is 500.00 | `INSUFFICIENT_FUNDS`; request stays `PENDING`; balances unchanged |
| AC-6 ✓ | Approve exactly the available amount | succeeds; available 0.00 |
| AC-7 ✓ | Approve an already-approved request | `INVALID_TRANSITION`; committed unchanged (not doubled) |
| AC-8 ✓ | Pay twice | 2nd → `INVALID_TRANSITION` with `existing_payment_id`; paid unchanged |
| AC-9 ✓ | Pay a PENDING or REJECTED request; approve a REJECTED/PAID one | `INVALID_TRANSITION` |
| AC-10 ✓ | 10 concurrent approvals of 100.00 requests on a 500.00 fund | exactly 5 succeed, 5 `INSUFFICIENT_FUNDS`; committed = 500.00 |
| AC-11 ✓ | N concurrent approvals of the same request | exactly 1 succeeds |
| AC-12 ✓ | CW approves / FIN approves / PM pays / FIN creates | `FORBIDDEN`, no change |
| AC-13 ✓ | Staff of nonprofit B reads/approves/pays request or fund of A, or creates using A's participant | `NOT_FOUND`, no change |
| AC-14 ✓ | `CB_STAFF_ID` unset, unknown, or inactive | every tool → `UNAUTHENTICATED` |
| AC-15 ✓ | Amount `"0"`, `"-5"`, `"1.234"`, `"abc"`, `"1e3"`, `"1000000.01"`, JSON number 300 | `VALIDATION_ERROR` (or SDK schema error); nothing created |
| AC-16 ✓ | Create with same `client_request_id` twice | 1 request; 2nd returns `replayed: true`; different payload → `IDEMPOTENCY_CONFLICT` |
| AC-17 ✓ | Tool argument tries to set `role`/`staff_id`/`nonprofit_id` | ignored/rejected; permissions unchanged |
| AC-18 ✓ | Direct SQL that bypasses the service (overspend, illegal transition, edit amount) | aborted by DB triggers |
| AC-19 ✓ | End-to-end over stdio MCP: list tools → create → approve → pay → summary with three identities | final summary paid 300.00, available 9,700.00 |
| AC-20 ✓ | Cents exactness: 0.10 + 0.20 approved | committed exactly 0.30 (30 cents) |

## 8. Implementation plan (ordered, with gates)

| # | Task | Depends | Done when / gate |
|---|---|---|---|
| T1 | Project skeleton, pinned deps, venv | – | `pip install -r requirements.txt` works |
| T2 | `money` parse/format | T1 | unit tests for AC-15/AC-20 pass |
| T3 | Schema + triggers + `reset` seed CLI | T1 | reset twice → identical row counts; AC-18 tests pass |
| T4 | Identity resolution + permission matrix | T3 | AC-12/14/17 unit tests pass |
| T5 | Service layer (pure Python, no MCP) | T2–T4 | AC-1..9, 13, 16 pass |
| T6 | Concurrency hardening | T5 | AC-10/11 pass repeatedly (run ×20) |
| T7 | MCP tool layer (schemas, error mapping, logging to stderr) | T5 | tools listed with input+output schemas |
| T8 | E2E stdio test + demo client | T7 | AC-19 passes; demo prints expected summary |
| T9 | Docs: README, traceability, AI notes | all | every FR/BR/SEC ID maps to code + test |

**Verification gate per task**: full `pytest` green before starting the next task; failing or
skipped checks are recorded in the README, never hidden.

**Delegating to an AI coding agent**: one task per prompt, giving it this spec section, the exact
files it may touch, and the acceptance tests that define done. Review the diff (not the summary)
for: queries missing `nonprofit_id`, money as float, writes outside a transaction, identity read
from arguments, `print` to stdout. Tests for money/permissions are written or reviewed by a human
first, so the agent cannot "pass" by weakening them.

## 9. Production security (HTTP-hosted MCP, not implemented)

- Server acts as an OAuth 2.1 **resource server** (MCP authorization spec): publishes Protected
  Resource Metadata (RFC 9728) pointing at the existing authorization server; unauthenticated
  requests get `401` + `WWW-Authenticate` with the metadata URL.
- Validate every bearer token: signature via the AS's JWKS (cached, rotated), `iss`, `aud` = this
  server's resource URI (RFC 8707 — rejects tokens minted for other APIs), `exp`/`nbf`, and required
  scope (e.g. `assistance:read`, `assistance:write`). Or use token introspection for opaque tokens.
  Never pass the token through to downstream services.
- Map `sub` (+ `iss`) → `staff` row via a server-side membership table (`staff.idp_subject`);
  nonprofit and role come from **our** database, not token claims a client could influence, so
  revocation and role changes are immediate. Unknown/inactive subject → 403.
- Scopes cap what a token may do; business roles decide within that cap (effective = intersection).
- TLS only, short-lived tokens, per-request audit log (staff, tool, request_id, outcome), rate limits.

## 10. Assumptions
A1 One server instance serves multiple nonprofits; tenancy is by `nonprofit_id`.
A2 A staff member has exactly one role and one nonprofit.
A3 Funds have no date ranges/expiry; allocations are fixed and set only by seed data.
A4 Any read role sees all of its nonprofit's requests (not only their own).
A5 Self-approval is not a concern because creators and approvers have different roles.
A6 Rejection requires a reason; `OTHER` purpose requires a description.
A7 Per-request cap $1,000,000.00 is a sanity limit, not a business policy.
A8 Inactive participants cannot receive new requests; existing ones still progress.

## 11. Open questions for the business
Q1 Should approvals have amount thresholds requiring a second approver? Q2 Can a request be
approved against a different fund than requested? Q3 Do funds have grant periods/expiry, and what
happens to commitments at period end? Q4 Should Approved-but-unpaid requests ever be released
(cancellation is out of scope now)? Q5 Per-participant or per-purpose limits? Q6 Should case
workers see only their own caseload? Q7 Required retention/audit rules for funders?

## 12. Revision log
| Version | Change | Reason |
|---|---|---|
| 1.0 | Initial specification (frozen copy: `SPEC_v1_initial.md`) | Written before implementation |
| 1.1 | §5: business errors are returned as a `CallToolResult(isError=true)` built by the server, not by raising the SDK's `ToolError`. | Found by the demo client: mcp 2.3 prefixes raised errors with `"Error executing tool <name>: "`, which broke the JSON error contract. Behavior of the contract unchanged; covered by `test_structured_success_and_error_envelope`. |
| 1.2 | §5: errors caught by the SDK's own argument-schema validation (e.g. JSON number for `amount`, unknown enum) are `isError` results with SDK-generated **plain text**, not the JSON envelope. Unknown extra arguments are **ignored** by the SDK (never reach business code). | Observed SDK behavior; rewriting the SDK validator is out of scope. No identity/role argument exists on any tool, so ignored extras cannot grant permissions (AC-17 test). |
| 1.3 | OPS-2: `reset` drops and recreates tables inside the existing database file instead of deleting the file. | On Windows a file that is open (running server, open test connection) cannot be deleted; the first test run failed with `WinError 32`. |
