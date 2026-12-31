# 0004 — Let graph dependencies determine readiness

**ADR-004 · Accepted and implemented · Python CLI.** Migrated from `99b23b1` (original date unknown where unstated).

Requirements: REQ-MOMO-005

PIM validates the plan and computes dependencies, containment and process occurrence readiness. Momotron schedules ready work and applies its decision gates before dispatch or close. A plan-level decision task remains open after rejection, so its direct and transitive dependents stay blocked across resume. Independent branches can proceed.

## Contract and evidence

[execution](../specs/execution.md)

- [Recover durable graph progress](../requirements-matrix.md#req-momo-005)

Source history for the migrated text (Git blame at the migration base) · `3261003c61`, `38c2363b3e`.
