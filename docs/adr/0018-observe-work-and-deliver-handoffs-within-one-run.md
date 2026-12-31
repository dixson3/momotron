# 0018 — Observe work and deliver handoffs within one run

**ADR-018 · Accepted and implemented · Python CLI.** Migrated from `99b23b1` (original date unknown where unstated).

Requirements: REQ-MOMO-021, REQ-MOMO-024

Only the latest eligible run can be watched. A superseded, stopped, sealed or legacy run without control state cannot acquire a watch. `graph watch` samples state with bounded probes and runs the pinned `plan-observer` process in disposable storage. The observer epoch identifies the current timer. The controller token identifies the permitted writer. The control generation revokes work across a stop. A request generation protects one operator decision. After lease expiry the operator can start a replacement timer that claims a new epoch while preserving the control generation and cursor. It records gaps and reconciles fresh facts before delivering another wake. Watching gives no right to replace a missing controller. The operator must inspect the run and authorize a launch.

`graph observe` uses saved samples for watched runs or explicit snapshots and a bounded live probe otherwise. A stale or incomplete read can leave the current state unknown. On a gap or probe timeout, preserve the historical sample and inspect the live run before acting. Check identity, freshness and age before relying on a decision. Historical samples describe earlier work. Heartbeat proves liveness only. Changes to accepted results, artifacts, the frontier or verification checkpoints show progress. Probe cleanup releases temporary store ownership without shutting down other clients.

`handoffs.json` records durable events by generation and attempt. Delivery checks the current observer epoch, control generation and run state. The journal keeps pending, claimed and acknowledged entries. An accepted PIM result can settle a redundant wake. Only an already authorized controller claims wakes at a decision boundary after reobserving. Duplicate notifications confer no extra effects. Foreground work stays with the foreground session. See [watch a single run](../graph-runtime.md#watch-a-single-run).

## Contract and evidence

[recovery](../specs/recovery.md)

- [Observe one run](../requirements-matrix.md#req-momo-021)
- [Reconcile observer delivery](../requirements-matrix.md#req-momo-024)

Related decisions · [ADR-020](0020-seal-observation-at-terminal-publication.md), [ADR-022](0022-supervise-registered-native-runs-locally.md)

Source history for the migrated text (Git blame at the migration base) · `ad9e9f0fd4`.
