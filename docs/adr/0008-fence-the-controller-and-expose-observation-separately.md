# 0008 — Fence the controller and expose observation separately

**ADR-008 · Accepted and implemented · Python CLI.** Migrated from `99b23b1` (original date unknown where unstated).

Requirements: REQ-MOMO-015, REQ-MOMO-016, REQ-MOMO-018

The run control generation fences stopped launches. A controller lease binds an owner to a fencing token. A replacement receives a new token. The runtime checks ownership and expiry at mutation boundaries. The native launch receipt and the agent turn grant identify the permitted caller. The runtime checks launch, turn and lease again under the guard before committing. An intervention has a separate generation for the operator decision. Use the open request’s `request_id`, `generation`, `options` and the operator’s name. Exit 11 can report a rejected gate, recovery hold or uncertain verification. Check `graph observe` and the agent’s `observe.interventions` field. Filter `graph interventions` history by `status: open`. Relay only the operator’s choice for a current request with its ID, exact generation, listed option and actor. A wait without a valid request calls for inspection.

Agent verbs verify a private per-launch grant at acquisition. The runtime binds a native child to its startup receipt. The mutation guard checks the current launch, owner, lease token and expiry under exclusion. An attempt lock stays with a supervised writer while the controller lock is free. Result admission checks the issued packet and destination, current process and occurrence, claimant, turn completion and artifact digests. This applies equally to EDN and Ladybug. Momotron makes a best-effort record of selected denials in `sessions/write-denials.jsonl`, retaining at most 64 entries. A missing line cannot prove permission. Worker authority covers the assigned outputs, reply and release evidence. The attempt guard excludes a second writer while work is live. Formatting follows artifact identity checks. Publication can retain that log as indexed evidence. Inspect the [role table and recovery steps](../graph-runtime.md#write-authority-and-trust-boundaries) for actor attribution and limits. Administrative access, direct PIM use and same-UID writes are trusted. The graph runtime offers no shell isolation.

## Contract and evidence

[recovery](../specs/recovery.md)

- [Run the native controller](../requirements-matrix.md#req-momo-015)
- [Fence writers and expose observation](../requirements-matrix.md#req-momo-016)
- [Renew and transfer controller leases](../requirements-matrix.md#req-momo-018)

Related decisions · [ADR-019](0019-revoke-execution-before-process-cleanup.md), [ADR-022](0022-supervise-registered-native-runs-locally.md)

Source history for the migrated text (Git blame at the migration base) · `3261003c61`, `ad9e9f0fd4`.
