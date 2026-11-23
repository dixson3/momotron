# Implementation handoff

Use the [architecture decisions](architecture.md) for the design of Momotron and the [README](../README.md) for installation and CLI usage.

Use `status` to inspect a graph plan, `run` to advance it and `resume` to reopen its run store. The [graph runtime guide](graph-runtime.md) covers controller sessions and operator decisions. The [PIM setup guide](pim-backend.md) covers binding installation and compatibility.

## Completed work and evidence

- The YAML bootstrap exercised installation, review, execution, recovery and relocation. [Bootstrap validation](validation/bootstrap.md).
- Configurable planning added objective-driven drafting and review. Later regressions cover publication exclusion and cancellation of a bound review. [Planning outcome](plans/configurable-planning/plan.md) and [reproducible checks](validation/configurable-planning.md).
- Supervised execution passed local acceptance. The operator skipped live evaluation and rollout. [Accepted results and operational limits](validation/current-state.md).
- The PIM integration merged at `3c84835` after independent review of its repaired submission checks. [Merge outcome and native-binding tests](plans/pim-integration-merge/plan.md).
