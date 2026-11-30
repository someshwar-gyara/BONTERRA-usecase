# AI-assisted workflow (evidence)

Tool: Claude Code (agentic coding assistant in VS Code). The brief PDF was given to it with the
instruction to build the solution. The spec was written before any code. Each step below was checked
with evidence that does not depend on the AI's own claims.

### 1. Requirements analysis / specification
- **Prompt context:** I have attached a PDF that contains the complete take-home assignment requirements.
Your task is to read and analyze the entire PDF carefully and build the complete project based on all the requirements specified in it.
- **AI output:** `docs/SPEC.md` v1.0 (frozen as `SPEC_v1_initial.md`). Decisions it proposed that go beyond
  the brief: derive balances from request and payment rows instead of keeping counters
  (`available = allocation − committed − paid`); return `NOT_FOUND` rather than `FORBIDDEN` for other
  nonprofits' records; a `client_request_id` idempotency key for create (the brief only covers retries
  of approve and pay); a fixed check order (identity → role → validation → lookup → state → funds).
- **Independent check:** each rule became a numbered acceptance criterion (AC-1..20) with an automated test.
  The brief's worked example ($10,000 → approve $300 → $9,700 available → pay → $300 paid, $0 committed,
  $9,700 available) is asserted exactly in `test_brief_example_create_approve_pay` and in the stdio demo output.

### 2. Implementation planning / coding
- **Context:** pip installed `mcp==2.3.0`. That is newer than the version the assistant knew, and v1 code
  (`from mcp.server.fastmcp import FastMCP`) would no longer import.
- **AI action / correction:** instead of writing v1-style code from memory, it read the installed SDK
  source (`mcp/server/fastmcp.py` is now a stub saying *"FastMCP was renamed to MCPServer"*;
  `mcp/client/client.py` shows the new `Client(StdioServerParameters | MCPServer)` API). It also checked
  that sync tools run in worker threads (`func_metadata.py`: `anyio.to_thread.run_sync`), which led to
  the design of one SQLite connection per tool call plus `BEGIN IMMEDIATE`.
- **Independent check:** `list_tools()` shows all 10 tools with input *and* output schemas
  (`test_tools_publish_input_and_output_schemas`); the stdio demo runs against the real server process.

### 3. Debugging / verification
- **Bug 1 (found by the demo, not by unit tests):** the demo crashed with `KeyError: 'details'` on the
  payment-retry step. The error text was `Error executing tool record_payment: {"error": …}`. The cause,
  traced to `mcp/server/mcpserver/tools/base.py` L210, is that the SDK prefixes every raised `ToolError`.
  **Fix:** the tool layer returns `CallToolResult(is_error=True)` with the exact JSON. The SDK passes that
  through unchanged (`func_metadata.py` L204). Recorded as SPEC revision 1.1 and locked in by
  `test_structured_success_and_error_envelope`.
- **Bug 2:** the first full test run had 1 failure: `reset` hit `WinError 32` because it deleted a DB
  file that another connection still had open (a running server on Windows would hit the same thing).
  **Fix:** reset now drops and recreates tables in place (SPEC revision 1.3); the test closes its connection.
- **Verifying the concurrency protection (mutation check):** a throwaway script replaced
  `BEGIN IMMEDIATE` with a deferred `BEGIN` and raced 10 approvals of $100 against a $500 fund, 10 rounds.
  Result: `{'OK': 10, 'OperationalError': 90, 'overspent_rounds': 0}`. SQLite's snapshot isolation still
  prevented overspend, but only 1 approval per round succeeded and 9 failed with "database is locked",
  where the correct result is 5 approvals and 5 `INSUFFICIENT_FUNDS`. `test_competing_approvals_cannot_overspend`
  asserts exactly 5/5, so it would catch this regression. With the real code it passed 25 of 25 rounds.
- **Environment note (not an AI error):** the first SDK import failed with *"An Application Control
  policy has blocked this file"* (`win32job`, from pywin32). Importing each module on its own succeeded
  on retry, and the block has not come back. It looks like a one-time Windows Smart App Control check
  of the newly installed DLL.
