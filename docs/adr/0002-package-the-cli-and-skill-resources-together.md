# 0002 — Package the CLI and skill resources together

**ADR-002 · Accepted and implemented · Python CLI.** Migrated from `99b23b1` (original date unknown where unstated).

Requirements: REQ-MOMO-002, REQ-MOMO-011

The skill copy and wheel ship the same runtime, EDN process definitions, roles, tool registry and review assets. Resource discovery begins at the installed module. Skill registration, CLI installation, project initialization and provisioning the native PIM binding are separate operations.

## Contract and evidence

[execution](../specs/execution.md)

- [Install the CLI and bundled resources](../requirements-matrix.md#req-momo-002)
- [Expose skill instructions](../requirements-matrix.md#req-momo-011)

Related decisions · [ADR-001](0001-trace-behavior-to-executable-evidence.md)

Source history for the migrated text (Git blame at the migration base) · `3261003c61`, `38c2363b3e`.
