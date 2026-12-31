# 0010 — Publish a portable graph review page

**ADR-010 · Accepted and implemented · Python CLI.** Migrated from `99b23b1` (original date unknown where unstated).

Requirements: REQ-MOMO-009, REQ-MOMO-010

The graph review page presents plan nodes, dependencies and runs. Node controls are keyboard-accessible and support comments. The page records the digest of the rendered revision. A loopback server authenticates comment saves with a launch token and checks Host, Origin and comments revision. An identical retry is acknowledged. Reusing the ID with a different payload conflicts.

Rendering and saving share the page lock at publication. The renderer reads the latest saved comments under that lock, marks missing targets as orphaned and atomically replaces the page. Feedback import creates independently named snapshots with the HTML digest, rendered revision and comments revision.

## Contract and evidence

[verification](../specs/verification.md)

- [Import review comments with their source](../requirements-matrix.md#req-momo-009)
- [Preserve review evidence across renders and imports](../requirements-matrix.md#req-momo-010)

Source history for the migrated text (Git blame at the migration base) · `3261003c61`, `38c2363b3e`.

For the earlier authorization boundary see [ADR-009](0009-keep-trial-authorization-separate-from-execution.md).
