# Background result submission observation

Projection attempt `product:projections#2` completed and the agent controller accepted its result. The worker reported 40 focused tests passed and Ruff clean. Inspection afterward found that its ledger attempt had no `checks` field and the controller packet supplied `checks: []`, although the worker packet declares two acceptance checks.

The continuation driver had called `run` after the background worker ended. That command begins with `runner.resume`, which can ingest a result through `ledger.resume` before the ordinary `submit` path runs the declared checks. This is an existing execution-path limitation, outside the approved renderer-only scope. No runner code or ledger history was changed to conceal or repair it.

The temporary driver now waits for the acpx `turn_result`, explicitly invokes `momotron submit --attempt ...`, and only then invokes `run` for controller validation and the next dispatch. Integration and final acceptance must have actual check records before acceptance.

A primary-side rerun of the projection check command took place after integration had started editing the shared checkout: 38 passed, 2 failed on old single-SVG/browser selection expectations. That is an interim integrated-tree result, not a reproduction of the earlier projection snapshot. The integration worker is updating those tests for the multi-view UI. Final explicit-submit checks and independent acceptance must verify the complete implementation; prior worker claims do not replace them.
