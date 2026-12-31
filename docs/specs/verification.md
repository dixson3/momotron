# SPEC-003 · Verification

Requirements: REQ-MOMO-009, REQ-MOMO-010, REQ-MOMO-014, REQ-MOMO-020

[Decisions and executable checks](../requirements-matrix.md#req-momo-009)

Apply [foreground validation](../graph-runtime.md#planning-and-validation-foreground) and [record checks](../graph-runtime.md#record-results-and-replayable-provenance) to the selected revision. A review page accepts comment evidence. Reusing a comment ID with changed text fails. Preserve the source snapshot across imports. Historical trial permissions confer no graph write authority.

Run `momotron graph verify "$RUN_DIR"` against the reported run directory. Check the recorded store identity, indexed digests, replay and accepted artifact evidence. Investigate reported problems before sharing. For optional knowledge inputs follow [local OKF research](../graph-runtime.md#local-okf-research) and [independent review](../graph-runtime.md#review-and-apply-a-selected-okf-revision). Require approval tied to the selected revision. A changed draft or stale attempt invalidates that approval. Offline checks establish recorded consistency only.

## Decision and test lookup

- [REQ-MOMO-009 · Import review comments with their source](../requirements-matrix.md#req-momo-009) · [ADR-009](../adr/0009-keep-trial-authorization-separate-from-execution.md), [ADR-010](../adr/0010-publish-a-portable-graph-review-page.md)
- [REQ-MOMO-010 · Preserve review evidence across renders and imports](../requirements-matrix.md#req-momo-010) · [ADR-010](../adr/0010-publish-a-portable-graph-review-page.md)
- [REQ-MOMO-014 · Validate planning and review findings](../requirements-matrix.md#req-momo-014) · [ADR-006](../adr/0006-bind-review-to-an-identifiable-plan-revision.md), [ADR-015](../adr/0015-scan-credential-patterns-and-share-a-separate-edn-snapshot.md)
- [REQ-MOMO-020 · Bind OKF evidence and authorize updates](../requirements-matrix.md#req-momo-020) · [ADR-016](../adr/0016-bind-optional-knowledge-evidence-to-its-invoking-revision.md), [ADR-017](../adr/0017-require-independent-evidence-approval-and-installation-records-for-okf-updates.md)
