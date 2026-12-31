# 0005 — Persist attempts and results before acknowledging them

**ADR-005 · Accepted and implemented · Python CLI.** Migrated from `99b23b1` (original date unknown where unstated).

Requirements: REQ-MOMO-006, REQ-MOMO-007

PIM assigns an attempt to a claimed occurrence before dispatch. A clean claim with proof that no prompt started can receive its first launch. A timely completion can still be validated after the deadline. The original deadline survives interruption. Wait for live writers, including a surviving dispatch. For a supervised reply, the receiver matches the original launch, packet and attempt, checks timely completion and writer release, and validates the contract and declared bytes. A reply file or process exit alone cannot authorize submission. Missing proof, changed digests and uncertain tool effects park the attempt for operator inspection. Preserve edits and receipts. A recheck of restored bytes needs independent evidence and operator authorization.

Momotron records the formatted outcome and digest in `pending.json` before submitting to PIM, then writes `ack.json`. If the acknowledgement is lost, explicit execution of the same eligible run settles that pending digest. PIM acknowledges an identical accepted outcome and rejects a conflict. An external side effect may already have happened. Inspect its destination before considering another attempt. Consumed dispatch and close decisions can be refused. `resume` reopens the pinned store and checks its identity. Explicit execution settles pending submissions. Reopening leaves the control generation and hard stop in place. See [Prompt timeouts and recovery](../graph-runtime.md#prompt-timeouts-and-recovery).

## Contract and evidence

[execution](../specs/execution.md)

- [Record ledger evidence](../requirements-matrix.md#req-momo-006)
- [Replay graph commands through PIM](../requirements-matrix.md#req-momo-007)

Related decisions · [ADR-011](0011-use-the-pim-document-api-for-durable-graph-execution.md)

Source history for the migrated text (Git blame at the migration base) · `3261003c61`, `38c2363b3e`, `ad9e9f0fd4`.
