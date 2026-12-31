# 0007 — Pin the controller protocol and scope sessions to a run

**ADR-007 · Accepted and implemented · Python CLI.** Migrated from `99b23b1` (original date unknown where unstated).

Requirements: REQ-MOMO-008, REQ-MOMO-017, REQ-MOMO-031

First execution pins mode and protocol version 1 in controller state and a launch receipt. Fresh runs default to native. The detached Python controller requests each bounded decision from the graph and uses the worker session only for a dispatch. Agent mode assigns the same decisions to a named controller session through a pinned prompt packet. A historical two-session prompt identifies agent mode even if it predates explicit budgets. Inconsistent pins and mode changes stop before launch. Momorun explicitly selects agent mode and reuses the saved Sol model for both sessions.

Both modes share guarded closes and the [attempt protocol](../graph-runtime.md#prompt-timeouts-and-recovery). An independent waiter records completion for new synchronous prompts. Caller timeout can leave both the worker and the controller live. Match the original project, store, run, canonical workspace, mode, adapter and model before an authorized relaunch.


Migration mapping (2026-12-31). Require worker completion or confirmed cleanup.

## Contract and evidence

[execution](../specs/execution.md), [recovery](../specs/recovery.md)

- [Execute under the selected controller](../requirements-matrix.md#req-momo-008)
- [Recover interrupted dispatch](../requirements-matrix.md#req-momo-017)
- [Require worker completion or confirmed cleanup](../requirements-matrix.md#req-momo-031)

Related decisions · [ADR-021](0021-bind-execution-to-a-registered-linked-checkout.md), [ADR-022](0022-supervise-registered-native-runs-locally.md)

Source history for the migrated text (Git blame at the migration base) · `38c2363b3e`, `ad9e9f0fd4`, `d3533f7c31`.
