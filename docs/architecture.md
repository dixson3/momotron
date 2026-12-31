---
type: Architecture
okf_spec: MOMOTRON-DOC
description: Architecture decisions for graph planning, execution and review in Momotron.
---
# Momotron architecture decisions

Momotron runs EDN graph plans in per-run PIM stores. The [graph runtime guide](graph-runtime.md) describes the CLI and on-disk layout.

Use the [task index](adr/README.md), [capability specifications](specs/README.md) and [requirement matrix](requirements-matrix.md) for the shipped Python CLI.

The [decision log](adr/README.md) records accepted choices. [Contract checks](specs/README.md) describe the Python release. The optional [supervisor](local-supervision.md) manages native runs. Both controller modes can [bind a linked checkout](graph-runtime.md#pin-a-linked-checkout). The archived trial policy is historical.

## ADR-001 · Trace behavior to executable evidence

[ADR-001](adr/0001-trace-behavior-to-executable-evidence.md) · [REQ-MOMO-001](requirements-matrix.md#req-momo-001), [REQ-MOMO-012](requirements-matrix.md#req-momo-012), [REQ-MOMO-013](requirements-matrix.md#req-momo-013)

## ADR-002 · Package the CLI and skill resources together

[ADR-002](adr/0002-package-the-cli-and-skill-resources-together.md) · [REQ-MOMO-002](requirements-matrix.md#req-momo-002), [REQ-MOMO-011](requirements-matrix.md#req-momo-011)

## ADR-003 · Pin the inputs of each run

[ADR-003](adr/0003-pin-the-inputs-of-each-run.md) · [REQ-MOMO-003](requirements-matrix.md#req-momo-003), [REQ-MOMO-004](requirements-matrix.md#req-momo-004), [REQ-MOMO-030](requirements-matrix.md#req-momo-030)

## ADR-004 · Let graph dependencies determine readiness

[ADR-004](adr/0004-let-graph-dependencies-determine-readiness.md) · [REQ-MOMO-005](requirements-matrix.md#req-momo-005)

## ADR-005 · Persist attempts and results before acknowledging them

[ADR-005](adr/0005-persist-attempts-and-results-before-acknowledging-them.md) · [REQ-MOMO-006](requirements-matrix.md#req-momo-006), [REQ-MOMO-007](requirements-matrix.md#req-momo-007)

## ADR-006 · Bind review to an identifiable plan revision

[ADR-006](adr/0006-bind-review-to-an-identifiable-plan-revision.md) · [REQ-MOMO-004](requirements-matrix.md#req-momo-004), [REQ-MOMO-007](requirements-matrix.md#req-momo-007), [REQ-MOMO-014](requirements-matrix.md#req-momo-014), [REQ-MOMO-029](requirements-matrix.md#req-momo-029)

## ADR-007 · Pin the controller protocol and scope sessions to a run

[ADR-007](adr/0007-pin-the-controller-protocol-and-scope-sessions-to-a-run.md) · [REQ-MOMO-008](requirements-matrix.md#req-momo-008), [REQ-MOMO-017](requirements-matrix.md#req-momo-017), [REQ-MOMO-031](requirements-matrix.md#req-momo-031)

## ADR-008 · Fence the controller and expose observation separately

[ADR-008](adr/0008-fence-the-controller-and-expose-observation-separately.md) · [REQ-MOMO-015](requirements-matrix.md#req-momo-015), [REQ-MOMO-016](requirements-matrix.md#req-momo-016), [REQ-MOMO-018](requirements-matrix.md#req-momo-018)

## ADR-009 · Keep trial authorization separate from execution

[ADR-009](adr/0009-keep-trial-authorization-separate-from-execution.md) · [REQ-MOMO-009](requirements-matrix.md#req-momo-009)

## ADR-010 · Publish a portable graph review page

[ADR-010](adr/0010-publish-a-portable-graph-review-page.md) · [REQ-MOMO-009](requirements-matrix.md#req-momo-009), [REQ-MOMO-010](requirements-matrix.md#req-momo-010)

## ADR-011 · Use the PIM document API for durable graph execution

[ADR-011](adr/0011-use-the-pim-document-api-for-durable-graph-execution.md) · [REQ-MOMO-003](requirements-matrix.md#req-momo-003), [REQ-MOMO-005](requirements-matrix.md#req-momo-005), [REQ-MOMO-006](requirements-matrix.md#req-momo-006), [REQ-MOMO-007](requirements-matrix.md#req-momo-007), [REQ-MOMO-008](requirements-matrix.md#req-momo-008)

## ADR-012 · Keep run stores in EDN files by default

[ADR-012](adr/0012-keep-run-stores-in-edn-files-by-default.md) · [REQ-MOMO-019](requirements-matrix.md#req-momo-019)

## ADR-013 · Format declared artifacts when a result is accepted

[ADR-013](adr/0013-format-declared-artifacts-when-a-result-is-accepted.md) · [REQ-MOMO-008](requirements-matrix.md#req-momo-008)

## ADR-014 · Replace absolute bases in published graph runs

[ADR-014](adr/0014-replace-absolute-bases-in-published-graph-runs.md) · [REQ-MOMO-019](requirements-matrix.md#req-momo-019)

## ADR-015 · Scan credential patterns and share a separate EDN snapshot

[ADR-015](adr/0015-scan-credential-patterns-and-share-a-separate-edn-snapshot.md) · [REQ-MOMO-005](requirements-matrix.md#req-momo-005), [REQ-MOMO-007](requirements-matrix.md#req-momo-007), [REQ-MOMO-014](requirements-matrix.md#req-momo-014), [REQ-MOMO-019](requirements-matrix.md#req-momo-019)

## ADR-016 · Bind optional knowledge evidence to its invoking revision

[ADR-016](adr/0016-bind-optional-knowledge-evidence-to-its-invoking-revision.md) · [REQ-MOMO-020](requirements-matrix.md#req-momo-020)

## ADR-017 · Require independent evidence, approval and installation records for OKF updates

[ADR-017](adr/0017-require-independent-evidence-approval-and-installation-records-for-okf-updates.md) · [REQ-MOMO-020](requirements-matrix.md#req-momo-020)

### What each participant can authorize

[Read this section](adr/0017-require-independent-evidence-approval-and-installation-records-for-okf-updates.md#what-each-participant-can-authorize)

### What survives a failure

[Read this section](adr/0017-require-independent-evidence-approval-and-installation-records-for-okf-updates.md#what-survives-a-failure)

## ADR-018 · Observe work and deliver handoffs within one run

[ADR-018](adr/0018-observe-work-and-deliver-handoffs-within-one-run.md) · [REQ-MOMO-021](requirements-matrix.md#req-momo-021), [REQ-MOMO-024](requirements-matrix.md#req-momo-024)

## ADR-019 · Revoke execution before process cleanup

[ADR-019](adr/0019-revoke-execution-before-process-cleanup.md) · [REQ-MOMO-022](requirements-matrix.md#req-momo-022)

## ADR-020 · Seal observation at terminal publication

[ADR-020](adr/0020-seal-observation-at-terminal-publication.md) · [REQ-MOMO-023](requirements-matrix.md#req-momo-023)

## ADR-021 · Bind execution to a registered linked checkout

[ADR-021](adr/0021-bind-execution-to-a-registered-linked-checkout.md) · [REQ-MOMO-025](requirements-matrix.md#req-momo-025)

## ADR-022 · Supervise registered native runs locally

[ADR-022](adr/0022-supervise-registered-native-runs-locally.md) · [REQ-MOMO-026](requirements-matrix.md#req-momo-026), [REQ-MOMO-027](requirements-matrix.md#req-momo-027), [REQ-MOMO-028](requirements-matrix.md#req-momo-028)
