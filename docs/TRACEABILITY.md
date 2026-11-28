# Requirement → implementation → test mapping

Paths are relative to the repo root. `svc` = `src/community_bridge/service.py`. All tests listed pass (see `docs/test-output.txt`).

| Req | Implementation | Tests |
|---|---|---|
| FR-1 participant lookup | `svc` `list_participants` (L82); tool `list_participants` | `test_workflow::test_summary_totals_and_lookups`, `test_permissions::test_cross_nonprofit_access_is_not_found` |
| FR-2 fund lookup | `svc` `list_funds` (L97), `_fund_summaries` (L298) | `test_summary_totals_and_lookups` |
| FR-3 create request, no reservation | `svc` `create_request` (L147); trigger `trg_request_insert_pending` | `test_brief_example_create_approve_pay`, `test_pending_requests_may_exceed_fund_but_approvals_cannot`, `test_create_validation` |
| FR-4 approve + reserve | `svc` `approve_request` (L206) | `test_brief_example…`, `test_approve_exactly_available_amount`, `test_insufficient_funds_leaves_state_unchanged` |
| FR-5 reject | `svc` `reject_request` (L224) | `test_reject_leaves_funding_unchanged`, `test_reject_requires_reason` |
| FR-6 pay once, committed→paid | `svc` `record_payment` (L237); `payments.request_id UNIQUE`; `trg_payment_valid` | `test_brief_example…`, `test_payment_retry_is_rejected…`, `test_unique_payment_per_request` |
| FR-7 retrieve/list requests | `svc` `get_request` (L119), `list_requests` (L124) | `test_list_requests_filters`, `test_all_roles_can_read` |
| FR-8 funding summary | `svc` `get_funding_summary` (L101) | `test_summary_totals_and_lookups`, `test_cent_exactness` |
| FR-9 whoami | `svc` `whoami` (L74) | `test_whoami_reflects_server_side_identity` |
| BR-1 state machine | `svc` `_require_status`, `_transition`; trigger `trg_request_transition` (db.py L125) | `test_illegal_transitions`, `test_trigger_blocks_illegal_transition_and_edits` |
| BR-2 immutability | no update tool exists; trigger `trg_request_immutable` (db.py L116) | `test_trigger_blocks_illegal_transition_and_edits` |
| BR-3 exact cents | `money.py` `parse_amount` (L13), `format_cents`; INTEGER columns | `test_money.py` (all), `test_cent_exactness`, `test_invalid_inputs_rejected_at_mcp_boundary` |
| BR-4 atomic approval | `db.py` `write_transaction` (BEGIN IMMEDIATE, L28); trigger `trg_request_no_overspend` (L131) | `test_concurrency.py` (3 races × 5 rounds), `test_trigger_blocks_overspend_bypassing_service` |
| BR-5 retries | conditional updates + status checks; `client_request_id` UNIQUE key | `test_repeated_approval_does_not_double_reserve`, `test_payment_retry…`, `test_idempotent_create`, `test_concurrent_payment_retries_pay_once` |
| BR-6 failures change nothing | single transaction per write, rollback on any exception | every failure test compares `snapshot(db)` before/after |
| SEC-1 trusted identity | `server.py` `build_server` reads `CB_STAFF_ID` (L64); no identity args | `test_tools_publish_input_and_output_schemas`, `test_extra_identity_arguments_do_not_grant_permissions`, `test_stored_text_does_not_grant_permissions` |
| SEC-2 missing/unknown/inactive | `auth.py` `resolve_caller` (L51) per call | `test_missing_unknown_or_inactive_identity` (7 variants), `test_stdio_missing_or_unknown_identity_is_rejected` |
| SEC-3 roles | `auth.py` `ROLE_PERMISSIONS` (L23), `Caller.require` (L42) | `test_permission_matrix_matches_spec`, `test_role_restrictions_leave_state_unchanged`, `test_role_checked_before_lookup` |
| SEC-4 tenant isolation | every query filters `nonprofit_id`; `_load_request` (L291); trigger `trg_request_same_tenant` | `test_cross_nonprofit_access_is_not_found`, `test_trigger_blocks_cross_tenant_request` |
| OPS-1 persistence | `db.py` SQLite file at `CB_DB_PATH` | all service tests use a real on-disk DB |
| OPS-2 reset | `seed.py` `reset_database` (L64), `python -m community_bridge.seed` | `test_reset_is_repeatable_and_clears_activity` |
| OPS-3 stdio, logs off stdout | `server.py` `configure_logging` (L56, stderr/file only); `run("stdio")` | `test_stdio_*` (a stray stdout write would corrupt the protocol stream) |
| OPS-4 pinned deps | `requirements.txt`, `requirements.lock`, `pyproject.toml` | – |
| AC-19 E2E via MCP | `demo.py` `run_demo` | `test_mcp_e2e::test_stdio_full_workflow_with_three_identities` |
