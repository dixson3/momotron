# 0003 — Pin the inputs of each run

**ADR-003 · Accepted and implemented · Python CLI.** Migrated from `99b23b1` (original date unknown where unstated).

Requirements: REQ-MOMO-003, REQ-MOMO-004, REQ-MOMO-030

Plan sources live in the selected project’s `plans_root`, which defaults to `.momotron/plans`. The state base is derived from the canonical source directory. Default sources keep state alongside `plan.edn`, and custom sources keep it under `.momotron/state/`. Validation snapshots the EDN definition by semantic digest. A run pins its revision, invoked and bundled processes, selected guidance and tool digests in an inputs manifest. PIM mounts each pinned definition in the run store. Revised validated definitions receive distinct mount names. Resume opens the recorded store. An explicit rerun creates another store.


Migration mapping (2026-12-31). Allocate unique plan aliases across checkouts.

## Contract and evidence

[execution](../specs/execution.md)

- [Freeze configuration and source inputs](../requirements-matrix.md#req-momo-003)
- [Resolve graph layout and dependencies](../requirements-matrix.md#req-momo-004)
- [Allocate unique plan aliases across checkouts](../requirements-matrix.md#req-momo-030)

Related decisions · [ADR-021](0021-bind-execution-to-a-registered-linked-checkout.md)

Source history for the migrated text (Git blame at the migration base) · `3261003c61`, `38c2363b3e`, `3b7b17a4dc`.
