# 0009 — Keep trial authorization separate from execution

**ADR-009 · Historical trial policy · Python CLI.** Migrated from `99b23b1` (original date unknown where unstated).

Requirements: REQ-MOMO-009

Historical live trials recorded authorization, prompt reservations and elapsed time. Those records remain part of the archived evidence. Graph execution treats a human request and its answer as durable state. A run result and authorization to publish are separate decisions.


Migration mapping (2026-12-31). Import review comments with their source.

## Contract and evidence

[verification](../specs/verification.md)

- [Import review comments with their source](../requirements-matrix.md#req-momo-009)

Source history for the migrated text (Git blame at the migration base) · `3261003c61`.

The historical authorization procedure has no current executable counterpart. The trace above concerns the later review boundary only. [ADR-010](0010-publish-a-portable-graph-review-page.md) owns the assertions about comment imports. The date of retirement is unknown.
