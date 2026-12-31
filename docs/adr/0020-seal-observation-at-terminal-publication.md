# 0020 — Seal observation at terminal publication

**ADR-020 · Accepted and implemented · Python CLI.** Migrated from `99b23b1` (original date unknown where unstated).

Requirements: REQ-MOMO-023

Publication checks store identity. A watched run, existing observation, journal or verified delivery triggers a portable observation. It records the outcome, generation, progress, gaps, handoff dispositions and shutdown inventory along with applicable acceptance checks. Under the controller guard, terminal commit rejects intervening control changes, revokes the observer lease and seals controlled runs against further monitoring writes. The portable index retains `controller/observer.json` when present, accepted attempt records, the applicable delivery receipt and indexed session evidence. Private coordination files stay local. Offline verification detects changes to indexed evidence without contacting the remote.

## Contract and evidence

[publication](../specs/publication.md)

- [Seal terminal observation](../requirements-matrix.md#req-momo-023)

Related decisions · [ADR-018](0018-observe-work-and-deliver-handoffs-within-one-run.md)

Source history for the migrated text (Git blame at the migration base) · `ad9e9f0fd4`.
