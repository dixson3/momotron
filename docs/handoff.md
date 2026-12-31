# Implementation handoff

Use the [architecture decisions](architecture.md) for the design of Momotron and the [README](../README.md) for installation and CLI usage.

Use `status` to inspect a graph plan, `run` to advance it and `resume` to reopen its run store. The [graph runtime guide](graph-runtime.md) covers controller sessions and operator decisions. The [PIM setup guide](pim-backend.md) covers binding installation and compatibility.

## Release check

Run `sh checks/release.sh "$BASE"` against the actual integration base before merge or release. It calls `uv run --frozen python checks/contracts.py --base "$BASE"` with the enabled repository policy, then Ruff and the diff check. A missing activation or stale impact record blocks the release. See [the intake and independent checks](../CONTRIBUTING.md) and [repository verification](validation/repository-check.md). Retain the reviewed SHA, environment, observed interfaces, exact check results, exceptions and owners with the release. Repeat after integration if the tree or base changes.

Run `momotron graph binding`. Even with `result: ok`, require `supported: true` and `stores.<chosen backend>: true`. Check `problems` for compatibility failures and `store_problems` for backend failures. Identify the loaded module by `file` and `source_revision`. The reported `site` can point to a fallback checkout. Treat `b1ad0f6` as the baseline and check advertised `pim-plan-contract` v3 compatibility, capability versions and features.

Before changing Ladybug schema, inventory the runs to continue. With the compatible binding, [reconcile each hard stop and lift its fence](graph-runtime.md#watch-a-single-run) with operator approval or defer the upgrade. Wait for controllers and store owners to exit without imposing another hard stop. Rebuild refuses a fenced run with `run-stopped`. The control-resume path opens the store, so an incompatible schema may also prevent lifting the fence (inferred from source). If stuck, preserve the store and receipts and escalate to the operator.

After the upgrade, obtain operator approval for the one-way `momotron graph rebuild PLAN --run ID` on each affected Ladybug run. Omitting `--run` selects the latest run. Verify each with `momotron graph resume PLAN --run ID`. EDN has no rebuild.

Run `momotron selftest` on a POSIX system with uv-managed Python and the configured PIM binding. It runs fresh EDN and Ladybug projects with a bundled fake worker. It checks binding compatibility, plan validation, controller execution, publication, verification, inspection, restore, store identity and owner cleanup. Fresh archives must have empty `absolute_paths` and `findings` lists. With PIM `b1ad0f6` on this macOS machine, the checkout command took about 9 seconds for EDN and 31 seconds for Ladybug.

From the checkout, run the slow install test with network access or warm npm and uv caches. It needs `npx`, uv, POSIX and Git history containing the previous release.

```bash
MOMOTRON_PIM_REQUIRE=1 uv run pytest tests/test_installation.py::test_global_installs_run_selftest_and_continue
```

The test runs both backends from a global skill install and a wheel CLI install in a scratch home. The wheel CLI also resumes, executes and publishes a run started with the previous release's default backend, then verifies that the store was retained. Earlier revisions wrote the continued run's pinned inputs, so the self-test skips the two fresh archive list checks for that run.

The binding compatibility check and a `pim` shim that fails if invoked supersede the earlier CLI and binding digest comparison. The `edn-run-stores` verification script is retained as historical evidence. [Historical release-verify.py](../.momotron/plans/edn-run-stores/runs/20261211-01/evidence/release-verify.py)

## Completed work and evidence

- The YAML bootstrap exercised installation, review, execution, recovery and relocation. [Bootstrap validation](validation/bootstrap.md).
- Configurable planning added objective-driven drafting and review. Later regressions cover publication exclusion and cancellation of a bound review. [Planning outcome](plans/configurable-planning/plan.md) and [reproducible checks](validation/configurable-planning.md).
- Supervised execution passed local acceptance. The operator skipped live evaluation and rollout. [Accepted results and operational limits](validation/current-state.md).
- The PIM integration merged at `3c84835` after independent review of its repaired submission checks. [Merge outcome and native-binding tests](plans/pim-integration-merge/plan.md).
