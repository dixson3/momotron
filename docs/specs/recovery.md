# SPEC-002 · Recovery

Requirements: REQ-MOMO-015, REQ-MOMO-016, REQ-MOMO-017, REQ-MOMO-018, REQ-MOMO-021, REQ-MOMO-022, REQ-MOMO-024, REQ-MOMO-031

[Decisions and executable checks](../requirements-matrix.md#req-momo-015)

Follow [resume and rerun](../graph-runtime.md#resume-and-rerun), [worker timeouts](../graph-runtime.md#prompt-timeouts-and-recovery), [observation](../graph-runtime.md#watch-a-single-run) and [explicit restart](../graph-runtime.md#hard-stop-and-explicit-restart). Resume uses the original run, backend and pinned controller protocol. Rerun creates a separate identity. Use the run ID and launch receipt to distinguish live ownership from an abandoned dispatch. Historical two-session runs keep agent mode.

Observe before replay. Exit 11 needs a matching human answer. Exit 12 can indicate foreground work or an active launch. Preserve the accepted attempt across interrupted acknowledgement. A terminal adapter event alone cannot complete work. Require the observed reply bytes, completion evidence and writer release. The default worker deadline is 1,800 seconds. If interruption cannot be confirmed, hold the attempt. Revoke authority before signalling a process and check its identity again. A replacement cannot use a stale lease.

## Decision and test lookup

- [REQ-MOMO-015 · Run the native controller](../requirements-matrix.md#req-momo-015) · [ADR-008](../adr/0008-fence-the-controller-and-expose-observation-separately.md)
- [REQ-MOMO-016 · Fence writers and expose observation](../requirements-matrix.md#req-momo-016) · [ADR-008](../adr/0008-fence-the-controller-and-expose-observation-separately.md)
- [REQ-MOMO-017 · Recover interrupted dispatch](../requirements-matrix.md#req-momo-017) · [ADR-007](../adr/0007-pin-the-controller-protocol-and-scope-sessions-to-a-run.md)
- [REQ-MOMO-018 · Renew and transfer controller leases](../requirements-matrix.md#req-momo-018) · [ADR-008](../adr/0008-fence-the-controller-and-expose-observation-separately.md)
- [REQ-MOMO-021 · Observe one run](../requirements-matrix.md#req-momo-021) · [ADR-018](../adr/0018-observe-work-and-deliver-handoffs-within-one-run.md)
- [REQ-MOMO-022 · Stop and restart under revocation](../requirements-matrix.md#req-momo-022) · [ADR-019](../adr/0019-revoke-execution-before-process-cleanup.md)
- [REQ-MOMO-024 · Reconcile observer delivery](../requirements-matrix.md#req-momo-024) · [ADR-018](../adr/0018-observe-work-and-deliver-handoffs-within-one-run.md)
- [REQ-MOMO-031 · Require worker completion or confirmed cleanup](../requirements-matrix.md#req-momo-031) · [ADR-007](../adr/0007-pin-the-controller-protocol-and-scope-sessions-to-a-run.md)
