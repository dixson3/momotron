# 0022 — Supervise registered native runs locally

**ADR-022 · Accepted and implemented · Python CLI.** Retrospective verified 2026-12-31 against `99b23b1`. Original alternatives undocumented.

Requirements: REQ-MOMO-026, REQ-MOMO-027, REQ-MOMO-028

An initiating client can exit while work remains. Persist a local registration and fence each effect against run authority. Process presence alone cannot establish permission to restart. Keep scheduling outside the portable graph so replay works without a daemon. Operators must protect the registry and resolve uncertain ownership.

Source: #49, `0e0c2e1`. See [operation](../local-supervision.md) and [acceptance](../validation/local-supervision.md).

## Contract and evidence

[supervision](../specs/supervision.md)

- [Register and inspect native service ownership](../requirements-matrix.md#req-momo-026)
- [Limit restarts and wake only eligible decisions](../requirements-matrix.md#req-momo-027)
- [Recheck service authority at protected effects](../requirements-matrix.md#req-momo-028)

Related decisions · [ADR-007](0007-pin-the-controller-protocol-and-scope-sessions-to-a-run.md), [ADR-008](0008-fence-the-controller-and-expose-observation-separately.md), [ADR-018](0018-observe-work-and-deliver-handoffs-within-one-run.md), [ADR-019](0019-revoke-execution-before-process-cleanup.md), [ADR-021](0021-bind-execution-to-a-registered-linked-checkout.md)

## Ownership and failure recovery

Restrict the service to registered local native runs. A SQLite observation can outlive a controller. Read run-local authority before an effect and consult PIM for the accepted work. Adoption requires matching live evidence. Bound replacement frequency to prevent repeated dispatch after a failure. Preserve a pending decision through suspension and restart. Keep private service data local so archives remain independently verifiable.

[Public delivery](../../tests/test_supervisor_public.py) checks one replacement, released replies and offline verification. The [registry](../../tests/test_service_registry.py) rejects agent mode and races a launch. See the [recovery rules](../specs/supervision.md) for escalation and cleanup.
