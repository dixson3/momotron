# SPEC-004 · Publication

Requirements: REQ-MOMO-019, REQ-MOMO-023

[Decisions and executable checks](../requirements-matrix.md#req-momo-019)

Use the selected run and its recorded backend. Follow [retention](../graph-runtime.md#retain-a-published-run-before-worktree-cleanup), [credential handling](../graph-runtime.md#credential-handling), [sanitized copies](../graph-runtime.md#sanitized-copies) and [store selection](../graph-runtime.md#run-store-backends). Verify accepted bytes and store identity before sealing. Preserve the digest mapping across path rewriting and retry. Resolve drift, remote mismatch and credential findings before distributing a copy. A sanitized copy has separate evidence. Pattern scanning cannot guarantee secret removal.

EDN is the default for new stores. Ladybug remains readable using the recorded DSN. Publication leaves backend choice intact. Terminal publication seals observation. Offline replay uses the archive and indexed receipts. It cannot authorize live recovery, reconstruct removed local settings or establish current Git ownership.

## Decision and test lookup

- [REQ-MOMO-019 · Record and verify portable runs](../requirements-matrix.md#req-momo-019) · [ADR-012](../adr/0012-keep-run-stores-in-edn-files-by-default.md), [ADR-014](../adr/0014-replace-absolute-bases-in-published-graph-runs.md), [ADR-015](../adr/0015-scan-credential-patterns-and-share-a-separate-edn-snapshot.md)
- [REQ-MOMO-023 · Seal terminal observation](../requirements-matrix.md#req-momo-023) · [ADR-020](../adr/0020-seal-observation-at-terminal-publication.md)
