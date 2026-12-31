# 0011 — Use the PIM document API for durable graph execution

**ADR-011 · Accepted and implemented · Python CLI.** Migrated from `99b23b1` (original date unknown where unstated).

Requirements: REQ-MOMO-003, REQ-MOMO-005, REQ-MOMO-006, REQ-MOMO-007, REQ-MOMO-008

`graph binding` can succeed while a backend fails. Check `supported`, the selected `stores` flag and the imported `file` and `source_revision`. The graph runtime checks the binding's published contract compatibility and every required capability before opening a run. PIM owns readiness, process routing, attempts and outcome replay. Momotron owns agent packets, tool dispatch, policy resolution and local review artifacts. A tool resolves against the bundled registry and its pinned digests before the occurrence is claimed. Write tools check their postcondition before applying changes. A replayed tool attempt uses the same operation key.

## Contract and evidence

[execution](../specs/execution.md)

- [Freeze configuration and source inputs](../requirements-matrix.md#req-momo-003)
- [Recover durable graph progress](../requirements-matrix.md#req-momo-005)
- [Record ledger evidence](../requirements-matrix.md#req-momo-006)
- [Replay graph commands through PIM](../requirements-matrix.md#req-momo-007)
- [Execute under the selected controller](../requirements-matrix.md#req-momo-008)

Related decisions · [ADR-005](0005-persist-attempts-and-results-before-acknowledging-them.md), [ADR-012](0012-keep-run-stores-in-edn-files-by-default.md)

Source history for the migrated text (Git blame at the migration base) · `3261003c61`, `38c2363b3e`, `ad9e9f0fd4`.
