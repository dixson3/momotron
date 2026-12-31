# 0006 — Bind review to an identifiable plan revision

**ADR-006 · Accepted and implemented · Python CLI.** Migrated from `99b23b1` (original date unknown where unstated).

Requirements: REQ-MOMO-004, REQ-MOMO-007, REQ-MOMO-014, REQ-MOMO-029

Planning hands out attempt-specific review packets. Reviewer and red-team roles work independently. A revision request requires dispositions for its findings. Policy resolution and sealing are tied to the validated revision and execution mount. Human interventions carry their request identity and generation. `--actor` records the operator name supplied by the caller. Authentication belongs to the invoking environment.

Review guidance distinguishes `BLOCKING`, `NONBLOCKING` and `DEFERRED` findings. A blocking finding identifies the consequence, evidence and minimum fix.


Migration mapping (2026-12-31). Resolve policy selection and enforce hooks.

## Contract and evidence

[execution](../specs/execution.md), [verification](../specs/verification.md)

- [Resolve graph layout and dependencies](../requirements-matrix.md#req-momo-004)
- [Replay graph commands through PIM](../requirements-matrix.md#req-momo-007)
- [Validate planning and review findings](../requirements-matrix.md#req-momo-014)
- [Resolve policy selection and enforce hooks](../requirements-matrix.md#req-momo-029)

Source history for the migrated text (Git blame at the migration base) · `3261003c61`, `38c2363b3e`.
