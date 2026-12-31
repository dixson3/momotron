# Architecture decision records

Choose a task below. Each record starts with its permanent number and status. The decision text gives the reason and impact. Where an original record omits alternatives or a decision date, those details are unknown. Git blame dates identify edits only. The bottom links identify later relationships and current checks. The four-digit filename is permanent. Keep gaps and add a new number for a replacement. Follow the requirement links to the [test matrix](../requirements-matrix.md). The layout follows PIM’s ADR index and EDN store record 0021 at `98a48af550f51aee5c66c7ef9280d3328e76fdf9`. All decision text is available here offline.

RFCs collect proposals and open questions. On disposition record the outcome there and link the deciding ADR back to the RFC. [Momorun delivery #102](../momorun-delivery-proposal.md) and [Rust #78/#79](../rust-orchestrator-assessment.md) remain proposals.

## Install and trace a run

- [Trace behavior to executable evidence](0001-trace-behavior-to-executable-evidence.md) (ADR-001)
- [Package the CLI and skill resources together](0002-package-the-cli-and-skill-resources-together.md) (ADR-002)
- [Pin the inputs of each run](0003-pin-the-inputs-of-each-run.md) (ADR-003)

## Schedule, review and control work

- [Let graph dependencies determine readiness](0004-let-graph-dependencies-determine-readiness.md) (ADR-004)
- [Persist attempts and results before acknowledging them](0005-persist-attempts-and-results-before-acknowledging-them.md) (ADR-005)
- [Bind review to an identifiable plan revision](0006-bind-review-to-an-identifiable-plan-revision.md) (ADR-006)
- [Pin the controller protocol and scope sessions to a run](0007-pin-the-controller-protocol-and-scope-sessions-to-a-run.md) (ADR-007)
- [Fence the controller and expose observation separately](0008-fence-the-controller-and-expose-observation-separately.md) (ADR-008)

## Interpret historical trials and graph feedback

- [Keep trial authorization separate from execution](0009-keep-trial-authorization-separate-from-execution.md) (ADR-009)
- [Publish a portable graph review page](0010-publish-a-portable-graph-review-page.md) (ADR-010)

## Choose storage and prepare portable evidence

- [Use the PIM document API for durable graph execution](0011-use-the-pim-document-api-for-durable-graph-execution.md) (ADR-011)
- [Keep run stores in EDN files by default](0012-keep-run-stores-in-edn-files-by-default.md) (ADR-012)
- [Format declared artifacts when a result is accepted](0013-format-declared-artifacts-when-a-result-is-accepted.md) (ADR-013)
- [Replace absolute bases in published graph runs](0014-replace-absolute-bases-in-published-graph-runs.md) (ADR-014)
- [Scan credential patterns and share a separate EDN snapshot](0015-scan-credential-patterns-and-share-a-separate-edn-snapshot.md) (ADR-015)

## Review knowledge sources and updates

- [Bind optional knowledge evidence to its invoking revision](0016-bind-optional-knowledge-evidence-to-its-invoking-revision.md) (ADR-016)
- [Require independent evidence, approval and installation records for OKF updates](0017-require-independent-evidence-approval-and-installation-records-for-okf-updates.md) (ADR-017)

## Observe, stop and seal a run

- [Observe work and deliver handoffs within one run](0018-observe-work-and-deliver-handoffs-within-one-run.md) (ADR-018)
- [Revoke execution before process cleanup](0019-revoke-execution-before-process-cleanup.md) (ADR-019)
- [Seal observation at terminal publication](0020-seal-observation-at-terminal-publication.md) (ADR-020)

## Select the checkout and supervise a native run

- [Bind execution to a registered linked checkout](0021-bind-execution-to-a-registered-linked-checkout.md) (ADR-021)
- [Supervise registered native runs locally](0022-supervise-registered-native-runs-locally.md) (ADR-022)
