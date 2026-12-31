# 0001 — Trace behavior to executable evidence

**ADR-001 · Accepted and implemented · Python CLI.** Migrated from `99b23b1` (original date unknown where unstated).

Requirements: REQ-MOMO-001, REQ-MOMO-012, REQ-MOMO-013

Tests associate requirements with `req(...)` markers. The requirements matrix maps IDs to test modules. Installation tests exercise the skill and wheel. The graph lifecycle tests exercise planning and execution against a native PIM binding. A handoff records the revision, environment, commands, results and skipped checks. A fake worker can verify the dispatch contract and recovery without certifying a live provider.

## Contract and evidence

[execution](../specs/execution.md)

- [Check the requirement map against test markers](../requirements-matrix.md#req-momo-001)
- [Exercise packaged workflows](../requirements-matrix.md#req-momo-012)
- [Deliver handoff evidence](../requirements-matrix.md#req-momo-013)

Related decisions · [ADR-002](0002-package-the-cli-and-skill-resources-together.md)

Source history for the migrated text (Git blame at the migration base) · `3261003c61`, `38c2363b3e`.
