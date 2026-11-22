---
type: Matrix
okf_spec: MOMOTRON-DOC
description: Architecture requirement IDs and the tests that exercise them.
---
# Requirement matrix

The [architecture decisions](architecture.md) define these IDs. The coverage test checks each row against the `pytest.mark.req` markers in `tests/`.

| Requirement | Test modules |
| :-- | :-- |
| REQ-MOMO-001 | `test_coverage.py` |
| REQ-MOMO-002 | `test_cli.py`, `test_installation.py` |
| REQ-MOMO-003 | `test_config.py`, `test_schema.py` |
| REQ-MOMO-004 | `test_bundles.py`, `test_portability.py` |
| REQ-MOMO-005 | `test_pim_convert.py`, `test_pim_parity.py`, `test_processes.py` |
| REQ-MOMO-006 | `test_ledger.py` |
| REQ-MOMO-007 | `test_pim_backend.py`, `test_pim_coordination.py`, `test_pim_submit_contract.py`, `test_runner.py` |
| REQ-MOMO-008 | `test_acpx_sessions.py`, `test_adapters.py` |
| REQ-MOMO-009 | `test_diagram_backend.py`, `test_native_diagrams.py`, `test_render.py` |
| REQ-MOMO-010 | `test_comments.py` |
| REQ-MOMO-011 | `test_skill.py` |
| REQ-MOMO-012 | `test_e2e.py`, `test_handoff.py`, `test_installation.py` |
| REQ-MOMO-013 | `test_handoff.py` |
| REQ-MOMO-014 | `test_planning.py`, `test_planning_inputs.py`, `test_planning_safety.py`, `test_review_policy.py` |
| REQ-MOMO-015 | `test_progress.py` |
| REQ-MOMO-016 | `test_supervisor.py` |
| REQ-MOMO-017 | `test_session_policy.py` |
| REQ-MOMO-018 | `test_controller_supervision.py` |
| REQ-MOMO-019 | `test_supervision_cli.py`, `test_trial_harness.py` |
