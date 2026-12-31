# Python capability contracts

At `99b23b1`, the Python CLI and its bundled protocols define compatibility. Use the [matrix](../requirements-matrix.md) for the exact evidence set. Each row names the test modules under `tests/`.

## [SPEC-001 · Execution](execution.md)

- [REQ-MOMO-001 · Check the requirement map against test markers](../requirements-matrix.md#req-momo-001)
- [REQ-MOMO-002 · Install the CLI and bundled resources](../requirements-matrix.md#req-momo-002)
- [REQ-MOMO-003 · Freeze configuration and source inputs](../requirements-matrix.md#req-momo-003)
- [REQ-MOMO-004 · Resolve graph layout and dependencies](../requirements-matrix.md#req-momo-004)
- [REQ-MOMO-005 · Recover durable graph progress](../requirements-matrix.md#req-momo-005)
- [REQ-MOMO-006 · Record ledger evidence](../requirements-matrix.md#req-momo-006)
- [REQ-MOMO-007 · Replay graph commands through PIM](../requirements-matrix.md#req-momo-007)
- [REQ-MOMO-008 · Execute under the selected controller](../requirements-matrix.md#req-momo-008)
- [REQ-MOMO-011 · Expose skill instructions](../requirements-matrix.md#req-momo-011)
- [REQ-MOMO-012 · Exercise packaged workflows](../requirements-matrix.md#req-momo-012)
- [REQ-MOMO-013 · Deliver handoff evidence](../requirements-matrix.md#req-momo-013)
- [REQ-MOMO-029 · Resolve policy selection and enforce hooks](../requirements-matrix.md#req-momo-029)
- [REQ-MOMO-030 · Allocate unique plan aliases across checkouts](../requirements-matrix.md#req-momo-030)

## [SPEC-002 · Recovery](recovery.md)

- [REQ-MOMO-015 · Run the native controller](../requirements-matrix.md#req-momo-015)
- [REQ-MOMO-016 · Fence writers and expose observation](../requirements-matrix.md#req-momo-016)
- [REQ-MOMO-017 · Recover interrupted dispatch](../requirements-matrix.md#req-momo-017)
- [REQ-MOMO-018 · Renew and transfer controller leases](../requirements-matrix.md#req-momo-018)
- [REQ-MOMO-021 · Observe one run](../requirements-matrix.md#req-momo-021)
- [REQ-MOMO-022 · Stop and restart under revocation](../requirements-matrix.md#req-momo-022)
- [REQ-MOMO-024 · Reconcile observer delivery](../requirements-matrix.md#req-momo-024)
- [REQ-MOMO-031 · Require worker completion or confirmed cleanup](../requirements-matrix.md#req-momo-031)

## [SPEC-003 · Verification](verification.md)

- [REQ-MOMO-009 · Import review comments with their source](../requirements-matrix.md#req-momo-009)
- [REQ-MOMO-010 · Preserve review evidence across renders and imports](../requirements-matrix.md#req-momo-010)
- [REQ-MOMO-014 · Validate planning and review findings](../requirements-matrix.md#req-momo-014)
- [REQ-MOMO-020 · Bind OKF evidence and authorize updates](../requirements-matrix.md#req-momo-020)

## [SPEC-004 · Publication](publication.md)

- [REQ-MOMO-019 · Record and verify portable runs](../requirements-matrix.md#req-momo-019)
- [REQ-MOMO-023 · Seal terminal observation](../requirements-matrix.md#req-momo-023)

## [SPEC-005 · Checkout](checkout.md)

- [REQ-MOMO-025 · Guard linked workspaces across launches](../requirements-matrix.md#req-momo-025)

## [SPEC-006 · Supervision](supervision.md)

- [REQ-MOMO-026 · Register and inspect native service ownership](../requirements-matrix.md#req-momo-026)
- [REQ-MOMO-027 · Limit restarts and wake only eligible decisions](../requirements-matrix.md#req-momo-027)
- [REQ-MOMO-028 · Recheck service authority at protected effects](../requirements-matrix.md#req-momo-028)
