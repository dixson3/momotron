# 0015 — Scan credential patterns and share a separate EDN snapshot

**ADR-015 · Accepted and implemented · Python CLI.** Migrated from `99b23b1` (original date unknown where unstated).

Requirements: REQ-MOMO-005, REQ-MOMO-007, REQ-MOMO-014, REQ-MOMO-019

Momotron redacts token patterns from worker and tool outcomes after validation and before submission. This preserves the run's ability to continue and lets retries use the digest of the redacted response. Suspected assignments are reported because ordinary text can match. Publication checks the journal and indexed files that it cannot rewrite before writing the terminal node. The terminal node pins the index and the operator's publication decision across retries.

A published journal is the authority for commands, actors and provenance. Changing a recorded value would break the command digests. Compression discards those events, so Momotron compresses an identity-preserving import into a scratch EDN store and keeps the authoritative archive and run store intact. The sanitized snapshot records the original head, identity and digests for comparison and pins its own graph and index. PIM refuses redaction in protected positions and supports redacting compression on EDN only. See [credential handling](../graph-runtime.md#credential-handling) and [sanitized copies](../graph-runtime.md#sanitized-copies).

## Contract and evidence

[execution](../specs/execution.md), [verification](../specs/verification.md), [publication](../specs/publication.md)

- [Recover durable graph progress](../requirements-matrix.md#req-momo-005)
- [Replay graph commands through PIM](../requirements-matrix.md#req-momo-007)
- [Validate planning and review findings](../requirements-matrix.md#req-momo-014)
- [Record and verify portable runs](../requirements-matrix.md#req-momo-019)

Related decisions · [ADR-014](0014-replace-absolute-bases-in-published-graph-runs.md)

Source history for the migrated text (Git blame at the migration base) · `f7de5a4a7f`.
