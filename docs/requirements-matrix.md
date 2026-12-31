---
type: Matrix
okf_spec: MOMOTRON-DOC
description: Architecture requirement IDs and the tests that exercise them.
---
# Requirement matrix

Read each row from the contract to its [decision](adr/README.md), [specification](specs/README.md) and pytest modules under `tests/`. The coverage test checks each row against the `pytest.mark.req` markers in `tests/`.

| Requirement | Contract | Decisions | Specification | Test modules |
| :-- | :-- | :-- | :-- | :-- |
| REQ-MOMO-001 | <a id="req-momo-001"></a>Check the requirement map against test markers | [ADR-001](adr/0001-trace-behavior-to-executable-evidence.md) | [SPEC-001](specs/execution.md) | `test_coverage.py` |
| REQ-MOMO-002 | <a id="req-momo-002"></a>Install the CLI and bundled resources | [ADR-002](adr/0002-package-the-cli-and-skill-resources-together.md) | [SPEC-001](specs/execution.md) | `test_cli.py`, `test_installation.py` |
| REQ-MOMO-003 | <a id="req-momo-003"></a>Freeze configuration and source inputs | [ADR-003](adr/0003-pin-the-inputs-of-each-run.md), [ADR-011](adr/0011-use-the-pim-document-api-for-durable-graph-execution.md) | [SPEC-001](specs/execution.md) | `test_config.py`, `test_graph_e2e.py` |
| REQ-MOMO-004 | <a id="req-momo-004"></a>Resolve graph layout and dependencies | [ADR-003](adr/0003-pin-the-inputs-of-each-run.md), [ADR-006](adr/0006-bind-review-to-an-identifiable-plan-revision.md) | [SPEC-001](specs/execution.md) | `test_graph_layout.py` |
| REQ-MOMO-005 | <a id="req-momo-005"></a>Recover durable graph progress | [ADR-004](adr/0004-let-graph-dependencies-determine-readiness.md), [ADR-011](adr/0011-use-the-pim-document-api-for-durable-graph-execution.md), [ADR-015](adr/0015-scan-credential-patterns-and-share-a-separate-edn-snapshot.md) | [SPEC-001](specs/execution.md) | `test_graph_execute.py`, `test_native_recovery.py` |
| REQ-MOMO-006 | <a id="req-momo-006"></a>Record ledger evidence | [ADR-005](adr/0005-persist-attempts-and-results-before-acknowledging-them.md), [ADR-011](adr/0011-use-the-pim-document-api-for-durable-graph-execution.md) | [SPEC-001](specs/execution.md) | `test_graph_execute.py`, `test_ledger.py` |
| REQ-MOMO-007 | <a id="req-momo-007"></a>Replay graph commands through PIM | [ADR-005](adr/0005-persist-attempts-and-results-before-acknowledging-them.md), [ADR-006](adr/0006-bind-review-to-an-identifiable-plan-revision.md), [ADR-011](adr/0011-use-the-pim-document-api-for-durable-graph-execution.md), [ADR-015](adr/0015-scan-credential-patterns-and-share-a-separate-edn-snapshot.md) | [SPEC-001](specs/execution.md) | `test_graph_execute.py`, `test_graph_tools.py`, `test_native_recovery.py`, `test_pim_backend.py`, `test_pim_coordination.py`, `test_pim_replay_formats.py`, `test_pim_shared_workspace.py`, `test_pim_submit_contract.py`, `test_surviving_dispatch.py` |
| REQ-MOMO-008 | <a id="req-momo-008"></a>Execute under the selected controller | [ADR-007](adr/0007-pin-the-controller-protocol-and-scope-sessions-to-a-run.md), [ADR-011](adr/0011-use-the-pim-document-api-for-durable-graph-execution.md), [ADR-013](adr/0013-format-declared-artifacts-when-a-result-is-accepted.md) | [SPEC-001](specs/execution.md) | `test_graph_execute.py`, `test_native_controller.py`, `test_write_authority.py` |
| REQ-MOMO-009 | <a id="req-momo-009"></a>Import review comments with their source | [ADR-009](adr/0009-keep-trial-authorization-separate-from-execution.md), [ADR-010](adr/0010-publish-a-portable-graph-review-page.md) | [SPEC-003](specs/verification.md) | `test_graph_feedback.py` |
| REQ-MOMO-010 | <a id="req-momo-010"></a>Preserve review evidence across renders and imports | [ADR-010](adr/0010-publish-a-portable-graph-review-page.md) | [SPEC-003](specs/verification.md) | `test_graph_feedback.py` |
| REQ-MOMO-011 | <a id="req-momo-011"></a>Expose skill instructions | [ADR-002](adr/0002-package-the-cli-and-skill-resources-together.md) | [SPEC-001](specs/execution.md) | `test_skill.py` |
| REQ-MOMO-012 | <a id="req-momo-012"></a>Exercise packaged workflows | [ADR-001](adr/0001-trace-behavior-to-executable-evidence.md) | [SPEC-001](specs/execution.md) | `test_graph_e2e.py`, `test_handoff.py`, `test_installation.py`, `test_selftest.py` |
| REQ-MOMO-013 | <a id="req-momo-013"></a>Deliver handoff evidence | [ADR-001](adr/0001-trace-behavior-to-executable-evidence.md) | [SPEC-001](specs/execution.md) | `test_handoff.py` |
| REQ-MOMO-014 | <a id="req-momo-014"></a>Validate planning and review findings | [ADR-006](adr/0006-bind-review-to-an-identifiable-plan-revision.md), [ADR-015](adr/0015-scan-credential-patterns-and-share-a-separate-edn-snapshot.md) | [SPEC-003](specs/verification.md) | `test_findings_check.py`, `test_graph_planning.py` |
| REQ-MOMO-015 | <a id="req-momo-015"></a>Run the native controller | [ADR-008](adr/0008-fence-the-controller-and-expose-observation-separately.md) | [SPEC-002](specs/recovery.md) | `test_graph_execute.py`, `test_native_controller.py` |
| REQ-MOMO-016 | <a id="req-momo-016"></a>Fence writers and expose observation | [ADR-008](adr/0008-fence-the-controller-and-expose-observation-separately.md) | [SPEC-002](specs/recovery.md) | `test_graph_lease.py`, `test_native_controller.py`, `test_observer_control.py`, `test_write_authority.py` |
| REQ-MOMO-017 | <a id="req-momo-017"></a>Recover interrupted dispatch | [ADR-007](adr/0007-pin-the-controller-protocol-and-scope-sessions-to-a-run.md) | [SPEC-002](specs/recovery.md) | `test_graph_execute.py`, `test_native_recovery.py`, `test_observer_delivery.py`, `test_surviving_dispatch.py` |
| REQ-MOMO-018 | <a id="req-momo-018"></a>Renew and transfer controller leases | [ADR-008](adr/0008-fence-the-controller-and-expose-observation-separately.md) | [SPEC-002](specs/recovery.md) | `test_graph_lease.py`, `test_native_controller.py` |
| REQ-MOMO-019 | <a id="req-momo-019"></a>Record and verify portable runs | [ADR-012](adr/0012-keep-run-stores-in-edn-files-by-default.md), [ADR-014](adr/0014-replace-absolute-bases-in-published-graph-runs.md), [ADR-015](adr/0015-scan-credential-patterns-and-share-a-separate-edn-snapshot.md) | [SPEC-004](specs/publication.md) | `test_graph_execute.py`, `test_graph_layout.py`, `test_graph_record.py`, `test_native_recovery.py`, `test_surviving_dispatch.py` |
| REQ-MOMO-020 | <a id="req-momo-020"></a>Bind OKF evidence and authorize updates | [ADR-016](adr/0016-bind-optional-knowledge-evidence-to-its-invoking-revision.md), [ADR-017](adr/0017-require-independent-evidence-approval-and-installation-records-for-okf-updates.md) | [SPEC-003](specs/verification.md) | `test_installation.py`, `test_okf_boundary.py`, `test_okf_env.py`, `test_okf_pins.py`, `test_okf_portability.py`, `test_okf_proposal.py`, `test_okf_protocol.py`, `test_okf_provider.py`, `test_okf_review.py`, `test_okf_stage.py`, `test_okf_sync_e2e.py`, `test_okf_sync_scope.py` |
| REQ-MOMO-021 | <a id="req-momo-021"></a>Observe one run | [ADR-018](adr/0018-observe-work-and-deliver-handoffs-within-one-run.md) | [SPEC-002](specs/recovery.md) | `test_observer_classify.py`, `test_observer_owner.py`, `test_observer_recipe.py`, `test_observer_status.py`, `test_observer_watch.py` |
| REQ-MOMO-022 | <a id="req-momo-022"></a>Stop and restart under revocation | [ADR-019](adr/0019-revoke-execution-before-process-cleanup.md) | [SPEC-002](specs/recovery.md) | `test_observer_control.py`, `test_observer_incidents.py`, `test_observer_shutdown.py` |
| REQ-MOMO-023 | <a id="req-momo-023"></a>Seal terminal observation | [ADR-020](adr/0020-seal-observation-at-terminal-publication.md) | [SPEC-004](specs/publication.md) | `test_observer_publish.py` |
| REQ-MOMO-024 | <a id="req-momo-024"></a>Reconcile observer delivery | [ADR-018](adr/0018-observe-work-and-deliver-handoffs-within-one-run.md) | [SPEC-002](specs/recovery.md) | `test_observer_delivery.py`, `test_observer_watch.py` |
| REQ-MOMO-025 | <a id="req-momo-025"></a>Guard linked workspaces across launches | [ADR-021](adr/0021-bind-execution-to-a-registered-linked-checkout.md) | [SPEC-005](specs/checkout.md) | `test_momorun_worktree.py`, `test_worktree_identity.py` |
| REQ-MOMO-026 | <a id="req-momo-026"></a>Register and inspect native service ownership | [ADR-022](adr/0022-supervise-registered-native-runs-locally.md) | [SPEC-006](specs/supervision.md) | `test_service_registry.py`, `test_supervisor_public.py` |
| REQ-MOMO-027 | <a id="req-momo-027"></a>Limit restarts and wake only eligible decisions | [ADR-022](adr/0022-supervise-registered-native-runs-locally.md) | [SPEC-006](specs/supervision.md) | `test_service_policy.py`, `test_service_waits.py` |
| REQ-MOMO-028 | <a id="req-momo-028"></a>Recheck service authority at protected effects | [ADR-022](adr/0022-supervise-registered-native-runs-locally.md) | [SPEC-006](specs/supervision.md) | `test_service_effects.py` |
| REQ-MOMO-029 | <a id="req-momo-029"></a>Resolve policy selection and enforce hooks | [ADR-006](adr/0006-bind-review-to-an-identifiable-plan-revision.md) | [SPEC-001](specs/execution.md) | `test_graph_policy.py` |
| REQ-MOMO-030 | <a id="req-momo-030"></a>Allocate unique plan aliases across checkouts | [ADR-003](adr/0003-pin-the-inputs-of-each-run.md) | [SPEC-001](specs/execution.md) | `test_plan_allocation.py`, `test_plan_names.py` |
| REQ-MOMO-031 | <a id="req-momo-031"></a>Require worker completion or confirmed cleanup | [ADR-007](adr/0007-pin-the-controller-protocol-and-scope-sessions-to-a-run.md) | [SPEC-002](specs/recovery.md) | `test_worker_deadline.py` |

For REQ-MOMO-020, `test_installation.py` checks the distribution inventories and exercises the packaged OKF sync example from an installed wheel and an independent skill copy. `test_okf_sync_e2e.py` drives isolated PIM stores through foreground evidence comparison, operator review, offline validation, graph settlement, recovery and publication. It covers concurrent stores, directory substitution, interrupted installation, reconciliation, receipt verification, acknowledgement replay and post-acceptance drift. See the [review and recovery commands](graph-runtime.md#review-and-apply-a-selected-okf-revision) and [authority boundaries](architecture.md#adr-017--require-independent-evidence-approval-and-installation-records-for-okf-updates).

For REQ-MOMO-019, the execution tests cover EDN session freshness, physical loads and attempt settlement. The layout tests cover the binding gate, lock errors and store identity. The record tests cover both backends' publication and restore with no `pim` executable on PATH and verify the tracked archives.

The execution tests cover token and suspected matches, malformed output keys and interrupted reply acceptance (REQ-MOMO-005 through REQ-MOMO-008, REQ-MOMO-015, REQ-MOMO-017 and REQ-MOMO-019). The tool tests cover redacted stdout, stderr, outputs and stored evidence (REQ-MOMO-007). The planning tests cover reporting via `plan-submit` and the refusal of an answer note (REQ-MOMO-014). The record tests cover publish refusal and resume on both backends, the EDN sanitized copy and source relation, unchanged source files, protected literals, cleanup and the Ladybug refusal (REQ-MOMO-019).

For REQ-MOMO-011, the skill tests parse the documented commands, resolve links in isolated skill copies and drive the Quick start through review, revision and validation with local EDN.

For REQ-MOMO-008 and REQ-MOMO-016, the write authority tests cover turn identity, live writer exclusion, stale ownership before effects, claim replacement, artifact aliases and retained refusal evidence. Observer control tests also fence queued writes and launches after owner replacement.

For REQ-MOMO-021, classification tests distinguish checkpoints, quiet turns and verification evidence. Owner tests check temporary owner cleanup and preserve an attaching client. Recipe tests reject changed pins and invalid decisions and bound the three observation steps. Status tests cover deadlines, partial probes, saved samples and owner cleanup. Watch tests exercise timer races, gaps and sealed runs.

For REQ-MOMO-022, control tests exercise revocation during launch, automatic work and submission, restart eligibility and concurrent restart. Incident tests cover public stop and restart during a live prompt and preservation of a pending gate. Shutdown tests check descendant cleanup, reused identities, misplaced receipts and refused signals.

For REQ-MOMO-023, publication tests reject a replaced store, changed artifacts and a mismatched remote. They exercise stop during verification, sealing, offline replay and tamper detection.

For REQ-MOMO-017, the delivery tests recover the original attempt after a reply, before submission and after acceptance. They hold an attempt missing completion proof even when a stale reply exists.

For REQ-MOMO-024, delivery tests exercise duplicate and reordered events, lost observer authority, stop races, verification budgets and foreground routing. Watch tests run the pinned process and check that a sealed run refuses reconciliation.

## New contract assertions

Run a named example with `uv run --frozen pytest -q tests/MODULE::FUNCTION`. The public delivery example also needs the environment in the [verification record](validation/doc-contracts.md).

- REQ-MOMO-025 · [test_momorun_worktree.py](../tests/test_momorun_worktree.py) · `test_delivery_guard`
- REQ-MOMO-025 · [test_worktree_identity.py](../tests/test_worktree_identity.py) · `test_manual_lease_prevents_first_binding`, `test_project_moves_with_store`
- REQ-MOMO-026 · [test_service_registry.py](../tests/test_service_registry.py) · `test_registration`, `test_stop_after_spawn_before_claim`
- REQ-MOMO-026 · [test_supervisor_public.py](../tests/test_supervisor_public.py) · `test_service_delivery`
- REQ-MOMO-027 · [test_service_policy.py](../tests/test_service_policy.py) · `test_budget`, `test_control_fence_after_reservation`
- REQ-MOMO-027 · [test_service_waits.py](../tests/test_service_waits.py) · `test_parked_policy_requires_complete_accepted_set`, `test_inspect_budget_tracks_window_and_escalation`
- REQ-MOMO-028 · [test_service_effects.py](../tests/test_service_effects.py) · `test_tool_start`, `test_retry_only_confirmed_unstarted_waiter`
- REQ-MOMO-029 · [test_graph_policy.py](../tests/test_graph_policy.py) · `test_resolve_reuses_legacy_absolute_policy_sources_in_decisions_and_gates`, `test_a_plan_include_without_a_rule_needs_params`
- REQ-MOMO-030 · [test_plan_allocation.py](../tests/test_plan_allocation.py) · `test_seed_growth_and_persistence_across_settings`, `test_project_subpath_separates_logical_roots`
- REQ-MOMO-030 · [test_plan_names.py](../tests/test_plan_names.py) · `test_plan_name_round_trips`, `test_generated_name_must_fit_without_truncation`
- REQ-MOMO-031 · [test_worker_deadline.py](../tests/test_worker_deadline.py) · `test_mac_boot_session`, `test_failed_evidence_write_closes_gate_and_reaps_child`
