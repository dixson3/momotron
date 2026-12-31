# 0019 — Revoke execution before process cleanup

**ADR-019 · Accepted and implemented · Python CLI.** Migrated from `99b23b1` (original date unknown where unstated).

Requirements: REQ-MOMO-022

An authorized hard stop increments the run control generation and revokes queued writes, turns and launches before cleanup. Repeat stop to refresh inventory in the same stopped generation. Compare `shutdown.complete` and the `gone`, `live` and `unknown` receipt sets with actual effects. Wait for live processes, resolve uncertain identities and inspect unregistered descendants and external writes with the operator. Process identity checks limit signaling to verified owned processes.

After reconciliation the operator can authorize `graph control-resume` with the exact stopped generation and original canonical workspace. See [hard stop and explicit restart](../graph-runtime.md#hard-stop-and-explicit-restart). The runtime rejects stale generations, unsettled submissions, superseded or terminal runs and incomplete shutdown. A successful lift advances the generation. Gates, holds and deadlines still apply. Launch the same eligible run separately.

## Contract and evidence

[recovery](../specs/recovery.md)

- [Stop and restart under revocation](../requirements-matrix.md#req-momo-022)

Related decisions · [ADR-008](0008-fence-the-controller-and-expose-observation-separately.md), [ADR-022](0022-supervise-registered-native-runs-locally.md)

Source history for the migrated text (Git blame at the migration base) · `ad9e9f0fd4`.
