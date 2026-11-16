# Momotron PIM backend: pre-merge submission-authority repair

- Worktree: `/Users/james/workspace/dixson3/momotron-pim-merge`, branch `integrate/pim-backend`
- Base: uncommitted merge of `296cc44` onto `eaa4a69` (MERGE_HEAD still `296cc44`)
- State: **uncommitted**. The repair is unstaged on top of the staged merge, plus one untracked test file.
- Not done: no push, deploy, PIM edits, changes to main, or commits.

## Blocker addressed

Previously `Workspace.submit` loaded `attempts/<…>/packet.json`, a file the worker can edit.
`_checks` rebuilt the node and checks from it, and `_submit_plan`/`_submit_occ` wrote the
result to `packet["result_path"]` and recorded `packet["artifact_dir"]`. A worker could delete
checks, inject check argv/cwd/params, or send the result write to a location of its choosing.

## Code changes

### `skills/momotron/scripts/momotron_lib/pim_backend.py`

- `_occ_spec(step, step_props, inv, element, n)`: new and read-only. It builds the Momotron node,
  the attempt id and the canonical attempt directory using only PIM state: `doc show` of the
  element, `doc show` of the process (`parameters`), and the step's `params` checked with
  `check_params`. `_handoff_occ` now uses it.
- `_plan_spec(alias, props, n)`: new and read-only. It builds the node from the plan node props
  (executor/checks/params, with the `pim-gap` check unchanged), the attempt id and the canonical
  directory. `_handoff_plan` now uses it.
- `_contract(node, adir)`: new. It holds the fields the runner owns: `bundle`, `process_dir`,
  `working_dir` (`R.working_dir`), `checks`, `result_path` and `artifact_dir`. `_handoff` copies
  these into the packet, so handoff and submit share one construction and nothing is duplicated.
- `_attempt_path(step, local, n)`: new. It is the canonical attempt directory and refuses
  (`unknown-attempt`) any path that resolves outside `<ws>/attempts`. `attempt_dir` now calls it.
- `submit`: still requires `packet.json` to exist so that behavior matches the old code, but it no
  longer reads it. `_submit_occ` and `_submit_plan` dropped the `packet` parameter. After the
  ownership and current-attempt checks pass (`current()` / `held()`, unchanged), each rebuilds the
  spec and contract from PIM, writes the result to the canonical `result_path`, runs checks
  against the trusted node and contract, and records the canonical `artifact_dir`. `_submit_occ`
  also confirms that the rebuilt attempt id matches the submitted one.
- `_checks(node, contract)`: now takes a trusted `gmod.Node` and contract. `_write_result` is a
  new helper.
- `attempt_holder(akey)`: new and read-only. It returns the holder recorded in PIM: the
  `claimant` of a plan attempt or the `actor` of a PIM occurrence attempt.
- `_ctx()`: a helper typed `Any` that wraps `_CtxShim`. It clears the pyright arg-type findings
  at the shim call sites and does not change behavior. In `current()`, an `occ is None` guard
  narrows the type for pyright.
- No changes to retry, takeover, resume, process/plan state semantics or the gateway logic. No
  graph or branching logic was added.

### `skills/momotron/scripts/momotron_lib/verbs_pim.py`

- `pim submit --as-holder` used to read the holder from `packet.json` (`claimant`). It now calls
  `ws.attempt_holder()`, so the holder comes from PIM. The flag's policy (an explicit operator
  exception, reported with a warning) is unchanged.
- Out of scope, flagged by pyright: `_binding` computed `site / "pim"` even when
  `binding_site()` returned `None`, which raised a TypeError. A one-line `site is None` guard now
  sends that case to the existing build path. This bug came from the merged branch.

## Documentation

- `docs/pim-backend.md`
  - The status line now describes an optional backend that is off by default (`backend: yaml`),
    enabled with `backend=pim`, reached through the `momotron pim` verbs, and dependent on a
    binding you build locally. The stale "isolated worktree for review" wording is gone.
  - New "Submission authority" subsection: what the contract is rebuilt from for each attempt
    kind, that editing the packet has no effect, and that a rejected submit writes no result and
    runs no check.
  - The `--as-holder` text now says the holder comes from PIM, never from `packet.json`.
  - New "Freeze" gap entry:
    - Freeze requires all workers to be stopped and all other handles closed, because the mode is
      read once per handle.
    - It is not transactional across instances, and a partial failure can leave `.db` files
      before the mode changes.
    - Back up first, restore that backup before retrying, and reopen handles afterwards.
    - Two scenarios are labelled as unverified or not reproduced: whether PIM rejects writes after
      a freeze, and a partial freeze.
    - No workspace-lock redesign was added.
- `README.md`: a short "Optional PIM backend" section before Limitations covering:
  - YAML is the default.
  - The separate `pim` verbs need an explicit opt-in.
  - The binding is built separately.
  - Concurrent CLI workers need distinct claimants.
  - Review, approval, `acpx`, progress and supervision are YAML-only.
  - It links to `docs/pim-backend.md`.
- `skills/momotron/SKILL.md`: a self-contained "Optional PIM backend" section before "Do not".
  It covers the same points plus "editing packet.json changes nothing at submit", and it has no
  link to repository docs.

## Regressions: `tests/test_pim_submit_contract.py` (new, 12 tests)

The tamper helper does what a worker can do to its own packet:

- replaces `checks` with an injected passing `sh -c touch <outside>/injected-abs` and a
  `touch injected-rel` with `cwd=<outside>`;
- sets `working_dir=<outside>`, `node.params={want: nope, min_sources: 99}` and
  `node.process=None`;
- sets `result_path=<outside>/result.json` and `artifact_dir=<outside>/artifacts`.

`assert_nothing_outside` then requires the outside directory to be empty: no injected marker and
no redirected write.

Plan tasks (an issue with `:rework {:max_cycles 1}`):

- `test_plan_tampered_checks_cannot_bypass_failing_check_then_exhausts`: the `false` check
  defined in PIM still runs. Attempt 1 gives `retry` and attempt 2 gives `exhausted`. The step
  becomes `blocked` and `next` returns `blocked-human`. The result is written in the canonical
  attempt directory and nothing appears outside.
- `test_plan_result_and_artifact_locations_stay_canonical`: `{artifacts}` and `{param:want}`
  expand from PIM (`test -s <adir>/artifacts/out.txt`, `test ok = ok`). The result is canonical,
  the recorded `artifact_dir` is canonical, and the step closes.
- `test_plan_artifacts_only_at_tampered_location_fail_the_trusted_check`: artifacts placed at a
  tampered `artifact_dir` do not satisfy the trusted check, so the decision is `retry`.
- `test_plan_honest_submission_accepts`: an untampered submit is accepted and `next` returns
  `completed`.
- `test_plan_rejected_submit_mutates_nothing`:
  - `not-claimant` (bob) leaves no result file, does not run the marker check, and leaves props
    unchanged.
  - A later `stale-attempt` does not overwrite the earlier result, does not run the check, and
    leaves props unchanged.
- `test_attempt_ids_cannot_escape_the_attempts_dir`: ids containing `..` are rejected as
  `unknown-attempt`.

Process occurrences (a copy of the research process; `retrieve` gets `:rework {:max_cycles 1}`
and replacement checks):

- `test_process_tampered_checks_cannot_bypass_failing_check_then_exhausts`: `retry`, then
  `exhausted`. The occurrence becomes `blocked` and `next` returns `blocked-human`. Nothing
  appears outside.
- `test_process_locations_and_params_come_from_pim`: `{param:min_sources}` expands to the
  step-bound value 3, not the tampered 99, and `{artifacts}` is canonical. The decision is
  `accept`. The PIM attempt records the canonical `artifact_dir` and does not mention the outside
  path. `next` moves on to `research/assess`.
- `test_process_honest_submission_and_planted_artifacts`: planted artifacts give `retry`, then
  an honest attempt 2 gives `accept`.
- `test_process_rejected_submit_mutates_nothing`: `not-claimant` and `stale-attempt` leave no
  result or overwrite, do not run the check, and leave `run-show` unchanged.

CLI:

- `test_as_holder_uses_the_pim_holder_not_the_packet_claimant[plan|process]`: the packet's
  `claimant` is changed to `mallory`, but `--as-holder` submits as the holder PIM recorded
  (`session-a`) and the submit is accepted.

## Validation

All runs used `MOMOTRON_PIM_REQUIRE=1` and
`MOMOTRON_PIM_SITE=/Users/james/workspace/dixson3/pim/target/pim-py/site`, invoked with
`uv run --frozen`. Log: `/tmp/momotron-pim-repair-tests.log`.

| Run | Result |
| :-- | :-- |
| Focused PIM (`test_pim_backend/convert/coordination/parity/submit_contract`) | 74 passed, 0 skipped, rc 0 |
| Full suite (`pytest -q -rs`) | 520 passed, 0 failed, 0 skipped, rc 0 (508 before + 12 new) |

Lint log: `/tmp/momotron-pim-repair-lint.log`.

- `ruff check .`: all checks passed.
- `git diff --check` and `git diff --cached --check`: clean. The new untracked test file has no
  whitespace errors.
- `ruff format --check` on the changed Python files still reports files to reformat. These come
  from code the merged branch left unformatted, the same baseline failure recorded in the merge
  validation. Not a gate, and not reformatted here.

## Remaining limitations

- `packet.json` must still exist for `submit` (`unknown-attempt` if it is missing), to keep the
  previous behavior. Its contents are not read.
- An in-process `Workspace.run` passes the in-memory packet that `next_work` built to
  `_run_script`. That packet is trusted, because it never comes back from disk, but the script
  executor's own argv/cwd still come from that packet object and not from a second PIM read.
- The worker can still write anywhere its OS permissions allow. This repair only stops `submit`
  from adopting worker-chosen check commands or locations. It does not protect against symlinks
  the worker places inside its own canonical attempt directory, for example
  `artifacts` → elsewhere.
- Freeze coordination is documented but not implemented: there is no mode re-read and no
  workspace lock. The scenarios of writes after a freeze and a partial freeze remain unverified.
- The other review LOW items are unchanged: `needs-takeover` and `blocked-human` share exit 11,
  the binding cache is process-wide, and EDN `:rework {:max_cycles 0}` is accepted without
  Momotron's schema range.
- `pytest -m slow`, the no-binding skip run and a CLI smoke test on a scratch copy were not
  repeated for this repair.
