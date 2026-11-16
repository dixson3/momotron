# Final verification: PIM backend merge

Independent verifier and merge operator: Opus 5.5 via acpx. Worktree
`momotron-pim-merge`, branch `integrate/pim-backend`. The uncommitted merge of `296cc44`
(`pim-edn-p7`) onto `eaa4a69` (`main`) was verified together with the submission repair.

## Verdict

**Pass.** The HIGH finding in [initial-review.md](initial-review.md) is closed: a worker-editable
`packet.json` controlling acceptance argv, cwd and params and the result/artifact locations.
No blocker remains. The merge was committed with the repaired tree as `3c84835` (parents
`eaa4a69`, `296cc44`), and `main` was fast-forwarded to it with `git merge --ff-only`.

## What was inspected (actual source, not the report)

- `pim_backend.py`
  - `Workspace.submit` checks that `packet.json` exists and does not read it.
  - `_submit_occ` and `_submit_plan` validate ownership and the current attempt (`current()` /
    `held()`) before any write or check. Only after that do they rebuild the node via
    `_occ_spec` / `_plan_spec`, using only PIM state: element props, process parameters, the
    step's bound params checked with `check_params`, and plan-node props.
  - The contract comes from `_contract(node, adir)`, using the canonical attempt directory from
    `_attempt_path`, which rejects any path outside `<ws>/attempts`.
  - `_submit_occ` also requires the rebuilt attempt id to equal the submitted one.
- `runner.run_checks` / `expand_argv` read `result_path`, `artifact_dir`, `working_dir` and
  `bundle` from the packet argument. In the PIM path that argument is the trusted contract.
  `{param:…}` is taken from the trusted node's params, and the argv and per-check `cwd` from the
  trusted node's checks. `working_dir` comes from `R.working_dir(ctx, node)`.
- `verbs_pim.py`: `--as-holder` uses `ws.attempt_holder()`, the claimant or actor recorded in PIM.
- `tests/test_pim_submit_contract.py` (11 functions, 12 cases):
  - The `tamper` helper rewrites the on-disk `packet.json`. It injects check argv and cwd,
    `working_dir`, params, `process`, `result_path` and `artifact_dir`.
  - `assert_nothing_outside` requires the out-of-tree directory to stay empty.
  - Tamper, location, planted-artifact, honest and rejected (`not-claimant`, `stale-attempt`)
    cases are each covered for both plan tasks and process occurrences. Escape via `..` and
    `--as-holder` are covered for both kinds.

- `verbs_pim.py` `pim submit` with no `--result` reads `attempt_dir(attempt)/result.json` (the
  canonical path), not `packet.json`. The `--result` help text still says "default: the packet's
  result_path". The wording is stale but has no effect on behavior. It is a LOW observation.

The tests settle the original attack, so no separate scratch reproduction was needed.

## Checks run by the verifier

All runs used `uv run --frozen` with `MOMOTRON_PIM_REQUIRE=1` and
`MOMOTRON_PIM_SITE=…/pim/target/pim-py/site`.

| Check | Result |
| :-- | :-- |
| Focused PIM tests (`backend`, `convert`, `coordination`, `parity`, `submit_contract`) | 74 passed, 0 skipped, rc 0 |
| `ruff check .` | All checks passed |
| `git diff --check`, `git diff --cached --check`, new test file | clean |

The focused run, Ruff and diff checks were re-run immediately before the merge commit, with the
same results. The full suite (520 passed, 0 skipped) is recorded in [submission-repair.md](submission-repair.md).
It was not repeated, because no code changed after it ran. `ruff format --check` fails on main as
a baseline and is not a gate.

## Packaging and optional-backend boundaries

The wheel/base-install validation in [candidate-validation.md](candidate-validation.md) was run
on the pre-repair merge. Since then the repair changed only module content, not file sets or
metadata.

- PIM is an optional extra (`pim` → `pydantic`). The base install imports and runs
  `momotron --help` / `momotron pim --help` without `pim` or `pydantic`.
- The new Python modules, EDN processes and skill files are in the wheel.
- `backend: yaml` remains the default. Every `pim` action except `binding` and `convert` refuses
  with `backend-disabled`. The native binding is built separately and is not a dependency.

## Retained limitations

- Freeze is not coordinated with live workers. The mode is read once per handle. Freeze requires
  all workers to be stopped and other handles closed. It is not transactional, and a partial
  failure can leave some `.db` files before the mode flips, so back up first and restore before
  retrying. Whether PIM rejects writes after a freeze, and the partial-freeze case, are unverified.
- `packet.json` must still exist for `submit`; its content is ignored.
- A worker can still write anywhere its OS permissions allow, including symlinks inside its own
  canonical attempt directory. Submit only refuses to adopt worker-chosen commands or locations.
- An in-process `Workspace.run` script executor uses the in-memory packet built by `next_work`.
  It is trusted, but it is not re-read from PIM.
- The LOW review items are unchanged:
  - `needs-takeover` and `blocked-human` share exit code 11.
  - The binding cache is process-wide.
  - EDN `:rework {:max_cycles 0}` bypasses Momotron's schema range.
- `pytest -m slow`, the no-binding skip run and the CLI smoke test on a scratch copy were not
  repeated after the repair.
- No push or redeployment. The source branch `pim-edn-p7` and its worktree are unchanged.
