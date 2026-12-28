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
| REQ-MOMO-003 | `test_config.py`, `test_graph_e2e.py` |
| REQ-MOMO-004 | `test_graph_layout.py` |
| REQ-MOMO-005 | `test_graph_execute.py`, `test_native_recovery.py` |
| REQ-MOMO-006 | `test_graph_execute.py`, `test_ledger.py` |
| REQ-MOMO-007 | `test_graph_execute.py`, `test_graph_tools.py`, `test_native_recovery.py`, `test_surviving_dispatch.py`, `test_pim_backend.py`, `test_pim_coordination.py`, `test_pim_replay_formats.py`, `test_pim_shared_workspace.py`, `test_pim_submit_contract.py` |
| REQ-MOMO-008 | `test_graph_execute.py`, `test_native_controller.py` |
| REQ-MOMO-009 | `test_graph_feedback.py` |
| REQ-MOMO-010 | `test_graph_feedback.py` |
| REQ-MOMO-011 | `test_skill.py` |
| REQ-MOMO-012 | `test_graph_e2e.py`, `test_handoff.py`, `test_installation.py`, `test_selftest.py` |
| REQ-MOMO-013 | `test_handoff.py` |
| REQ-MOMO-014 | `test_findings_check.py`, `test_graph_planning.py` |
| REQ-MOMO-015 | `test_graph_execute.py`, `test_native_controller.py` |
| REQ-MOMO-016 | `test_graph_lease.py`, `test_native_controller.py` |
| REQ-MOMO-017 | `test_graph_execute.py`, `test_native_recovery.py`, `test_surviving_dispatch.py` |
| REQ-MOMO-018 | `test_graph_lease.py`, `test_native_controller.py` |
| REQ-MOMO-019 | `test_graph_execute.py`, `test_graph_layout.py`, `test_graph_record.py`, `test_native_recovery.py`, `test_surviving_dispatch.py` |
| REQ-MOMO-020 | `test_installation.py`, `test_okf_boundary.py`, `test_okf_env.py`, `test_okf_pins.py`, `test_okf_portability.py`, `test_okf_protocol.py`, `test_okf_provider.py`, `test_okf_sync_e2e.py` |

For REQ-MOMO-020, `test_installation.py` checks the distribution inventories and exercises the packaged OKF sync example from an installed wheel and an independent skill copy. `test_okf_sync_e2e.py` drives isolated PIM stores through foreground evidence comparison, operator review, offline validation, graph settlement, recovery and publication. It covers concurrent stores, directory substitution, interrupted installation, reconciliation, receipt verification, acknowledgement replay and post-acceptance drift. See the [review and recovery commands](graph-runtime.md#review-and-apply-a-selected-okf-revision) and [authority boundaries](architecture.md#adr-017--require-independent-evidence-approval-and-installation-records-for-okf-updates).

For REQ-MOMO-019, the execution tests cover EDN session freshness, physical loads and attempt settlement. The layout tests cover the binding gate, lock errors and store identity. The record tests cover both backends' publication and restore with no `pim` executable on PATH and verify the tracked archives.

The execution tests cover token and suspected matches, malformed output keys and interrupted reply acceptance (REQ-MOMO-005 through REQ-MOMO-008, REQ-MOMO-015, REQ-MOMO-017 and REQ-MOMO-019). The tool tests cover redacted stdout, stderr, outputs and stored evidence (REQ-MOMO-007). The planning tests cover reporting via `plan-submit` and the refusal of an answer note (REQ-MOMO-014). The record tests cover publish refusal and resume on both backends, the EDN sanitized copy and source relation, unchanged source files, protected literals, cleanup and the Ladybug refusal (REQ-MOMO-019).
