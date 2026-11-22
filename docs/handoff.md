# Implementation handoff

Use the [architecture decisions](architecture.md) for the design of Momotron and the [README](../README.md) for installation and CLI usage.

For a YAML bundle, inspect `status`, then use `run` to advance. With the current adapter, carry out the returned packet, submit the result and run again. With acpx, call `run` again to collect a background result. The ledger records acceptance. Use `resume` after an interruption and reconcile uncertain effects before human recovery.

YAML is the default backend. The optional PIM backend has its own installation, supported operations and freeze precautions. [PIM backend](pim-backend.md).

## Completed work and evidence

- The YAML bootstrap exercised installation, review, execution, recovery and relocation. [Bootstrap validation](validation/bootstrap.md).
- Configurable planning added objective-driven drafting and review. Later regressions cover publication exclusion and cancellation of a bound review. [Planning outcome](plans/configurable-planning/plan.md) and [reproducible checks](validation/configurable-planning.md).
- Supervised execution passed local acceptance. The operator skipped live evaluation and rollout. [Accepted results and operational limits](validation/current-state.md).
- The PIM integration merged at `3c84835` after independent review of its repaired submission checks. [Merge outcome and native-binding tests](plans/pim-integration-merge/plan.md).
