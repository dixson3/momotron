# invoke — accepted

- Commit: pim 73ce8df "Bind callers to one process run per hook"
- Contract: ADR 0016 (`pim run invoke PROCESS --owner --hook [--plan --generation --params --digest]`, `run invocations OWNER`, `run caller RUN`; Python `Pim.invoke`/`invocations`/`invocation_caller`)
- Key (plan, owner, hook, generation); binding is the run node's `invocation` prop written in the run's create (one transaction).
- Acceptance tests:
  - Two epics, distinct runs; retry returns same run with no writes: crates/pim-app/tests/invoke.rs `two_epics_get_distinct_runs_and_a_retry_returns_the_same_run`; crates/pim-cli/tests/invoke_cli.rs `concurrent_ensure_retry_and_round_trip` (concurrent ensure → one created, one existing); crates/pim-py/tests/test_invoke.py
  - Parameter drift / stale generation / digest mismatch refused without writes: `drift_and_stale_generation_are_refused_without_writes`
  - Recursive invocation (direct + transitive) refused: `occurrence_owners_inherit_the_plan_and_recursion_is_refused`
  - Replay and export/import preserve bindings: pim-app replay test; CLI round trip
- Controller gates (independent): fmt OK; clippy OK; cargo test 103 suites / 810 passed / 0 failed; pytest 38 passed; docs/tutorial/verify.py passed
- Gaps: `pim run --help` header stale (deferred to parity: new process app revision); key lookup scans runs (no index); one flaky pre-existing pim-ladybug recovery_contract failure seen once by worker, passed 3/3 reruns.
