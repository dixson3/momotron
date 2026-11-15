---
type: Matrix
okf_spec: MOMOTRON-DOC
description: Requirement-to-test mapping for every REQ-MOMO requirement; enforced by tests/test_coverage.py.
---
# Requirement matrix

Tests associate with requirements through `@pytest.mark.req("REQ-MOMO-NNN")`.
`tests/test_coverage.py` fails when a requirement in `SPEC.md` has no marked test, or a marker
names an unknown requirement.

| Requirement | Issue | Test modules |
| :-- | :-- | :-- |
| REQ-MOMO-001 | 1.1 | `test_coverage.py` |
| REQ-MOMO-002 | 1.2 | `test_cli.py`, `test_installation.py` |
| REQ-MOMO-003 | 2.1 | `test_config.py`, `test_schema.py` |
| REQ-MOMO-004 | 2.2 | `test_bundles.py`, `test_portability.py` |
| REQ-MOMO-005 | 2.3 | `test_processes.py` |
| REQ-MOMO-006 | 3.1 | `test_ledger.py` |
| REQ-MOMO-007 | 3.2 | `test_runner.py` |
| REQ-MOMO-008 | 3.3 | `test_adapters.py` |
| REQ-MOMO-009 | 4.1 | `test_render.py` |
| REQ-MOMO-010 | 4.2 | `test_comments.py` |
| REQ-MOMO-011 | 5.1 | `test_skill.py` |
| REQ-MOMO-012 | 5.2 | `test_installation.py`, `test_e2e.py` |
| REQ-MOMO-013 | 5.3 | `test_handoff.py` |
| REQ-MOMO-014 | configurable-planning | `test_planning.py`, `test_e2e.py` (CLI planning lifecycle), `test_installation.py` (installed copy and wheel run planning) |
| REQ-MOMO-015 | supervised-execution-repair-1 | `test_progress.py` (ordering, identity, redaction, clocks, retention, CLI) |
| REQ-MOMO-016 | supervised-execution-repair-1 | `test_supervisor.py` (health, clocks, leases/fencing, idempotent actions, no dispatch, stop/resume) |
| REQ-MOMO-017 | supervised-execution-repair-1 | `test_session_policy.py` (defaults, schema, reuse, rotation, handoff verification, lost/relocated sessions, usage fallback, serialization) |
| REQ-MOMO-018 | supervised-execution-repair-1 | `test_controller_supervision.py` (probe by actual effects, rules-only fallback, validated fenced idempotent proposals, outage, call budget) |
| REQ-MOMO-019 | supervised-execution-repair-1 | `test_supervision_cli.py` (status evidence, CLI verbs, repair successors), `test_trial_harness.py` (frozen live graph, reservations, child decisions, frozen /2 checker) |
