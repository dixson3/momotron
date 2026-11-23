# Checkpoint: bounded-sessions (product:bounded-sessions#1)

## Changes
- schema.py: agent `executor.session {policy, group, max_tasks_per_generation, max_context_tokens}`
  and `executor.independent`; group required for group policies, finite task limit required for
  bounded-group, independent + group policy rejected. Packets carry `session` and `independent`.
- sessions.py: `effective_policy` (review/independent always fresh), `usage_tokens` (reported or
  unknown), `plan_session` (fresh/new/reuse/rotate/refuse: serialization, unreconciled
  interruption, lost/replaced/relocated session, digest change, task limit, context limit),
  `build_handoff` (ledger-built, artifact sha256 checked against runner-verified hashes),
  `commit_session`, `note_session`. Session names for groups use the group label, not the node.
- adapters_ext.py AcpxAdapter: group probe before dispatch, handoff blob + handoff.json on
  rotation, plan re-checked inside the intent transaction, reuse skips `sessions new`, refusal and
  unverified handoff fail before any prompt; group record stores session name and ACP ID.
- Fake acpx: optional reported usage (FAKE_ACPX_USAGE).
- SPEC REQ-MOMO-017 (+ amendment row), matrix row, coverage count 17, docs/architecture.md
  "Session policies".
- tests/test_session_policy.py (15 tests): default fresh, schema rules, reviewers fresh,
  persistent reuse with per-attempt results, actual bounded rotation with verified handoff,
  tampered verified artifact blocks rotation, lost session rotates, relocated bundle not reused,
  unsupported model, unknown-usage fallback, candidate/role changes, serialization and
  reconcile-required, stale output rejected.

## Commands (actual exit codes)
- `uv run pytest -q tests/test_session_policy.py tests/test_acpx_sessions.py tests/test_adapters.py`: exit 0, 55 passed
- `uv run pytest -q`: exit 0, 348 passed
- `uv run ruff check .`: exit 0

## Limits
- Only the acpx adapter reuses sessions; current/command dispatch are unchanged (fresh).
- Context-growth rotation needs acpx-reported usage; otherwise the task limit applies.
- Live comparison of policies is deferred (deferred-live-cases.md L5).

## Next
advisory-controller.
