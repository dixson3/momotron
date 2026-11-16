# Review: `pim-edn-p7` (296cc44) → Momotron main (3b1c419)

Read-only review. Merge base `fdd1768`. Branch: 1 commit, 18 files, +3757/−4. No application
code, PIM store, or git state was modified. Scratch work was confined to session scratch directories.

## Findings, by severity

### HIGH (blocking): acceptance checks and result path are read from the mutable on-disk `packet.json`

- `pim_backend.py` `Workspace.submit` (~L955-965) loads `attempts/<…>/packet.json` from disk.
  `_checks` (~L974-981) builds the check list from `packet["checks"]` and runs
  `R.run_checks` with `packet["working_dir"]`. `_submit_plan` and `_submit_occ` write the result
  to `packet["result_path"]`.
- The packet sits inside the worker's own attempt directory. `write_scope.protected` lists it as
  protected, but nothing enforces that.
- The YAML path differs. `runner.submit` (runner.py ~L841-861) takes checks from the graph node
  (`ctx.graph_for(run).nodes[...]`) and the packet from a content-addressed ledger blob. Its own
  comment says checks are "runner-verified, never worker-claimed".
- Reproduction (scratch `repro_packet.py`, run against the sibling `../pim` binding): an issue task
  with `:checks [{:name "never" :argv ["false"]}]` and `:rework {:max_cycles 0}`. The worker
  sets `checks=[]` and `result_path=<outside ws>` in its `packet.json`, then submits a succeeded
  result. Output: `decision: accept checks run: []`, `result written outside attempt dir: True`,
  then `next: completed`. A check that always fails was bypassed, and the CLI wrote a file to a path
  the worker chose.
- The same applies to `argv` and `cwd`, so a worker can also make the submitter run commands of its
  choosing during `submit`. This matters when `submit` runs with more authority than the worker.
- Fix: rebuild checks, working_dir, result_path and artifact_dir from PIM-owned state at submit time.
  For process tasks that means element props plus the invocation. For plan tasks it means plan-node
  props plus the attempt record. Or store a digest of the packet in the attempt record or PIM props
  and refuse a mismatch. Add a regression test equivalent to the reproduction.

### MEDIUM: freeze is not coordinated with live workers, and a partial freeze can't be retried cleanly

- `Workspace.__init__` reads `pim-workspace.json` once (L342), and the mode is never re-read. A
  long-running `pim run` worker started before `pim freeze` keeps addressing `*.inst.edn` with
  `frozen=False` after the freeze. Whether PIM rejects writes to an instance after a freeze was
  **not verified**. If it does not, those writes diverge silently from the `.db` files.
- `freeze()` (~L540-552) freezes each instance in turn and only then flips `mode`. If a later
  process freeze fails, `mode` stays `document` while some `.db` files already exist. Not
  reproduced.
- The docs don't cover either point. At minimum, document "freeze only with no active workers".
  Better: re-read mode on each operation, or have freeze take a workspace lock.

### LOW

- `cli.py` maps `needs-takeover` to exit code 11, the same as `blocked-human`. Scripts can only tell
  them apart through JSON `result`. This may be intentional, but it is not stated.
- `_parse_attempt` accepts `..` segments. It is not exploitable as far as I can tell, because the
  plan-node or occurrence lookup fails first. Still, validating ids against `[A-Za-z0-9_-]` would be
  cheap hardening.
- `binding()` caches the module process-wide, and `_load_from_site` replaces `sys.modules["pim"]`.
  A later `site` argument is ignored. Acceptable for a CLI, but worth noting for library use.
- An EDN plan accepted `:rework {:max_cycles 0}`, but the YAML schema enforces `_range(1, …)`. The
  PIM path does not apply Momotron's step schema to EDN props.

### Verified correct / documented limitations (not blockers)

- The plan-task rework bound (`failures ≤ max_cycles`) matches the YAML runner
  (`cycles < rework`, checked before the increment).
- Documented as unsupported: gate steps, `acpx`/`command` adapters, builtin executors,
  `approval_gate`, subprocess nodes, PIM-backed `recover`, takeover consuming one PIM retry,
  orphan runs, superset `dependency_outputs`, alias-ordered dispatch, bindings not re-validated.
  These should not hold up the merge. `init` rejects unsupported adapters and executors with
  `pim-gap`.
- Coordination design (frontier-checked writes, assignee ownership, idempotent takeover,
  `needs-takeover`) is consistent with the code read. The 31 coordination tests pass.

## Integration and conflict assessment

- `git merge-tree --write-tree HEAD 3b1c419` is clean (tree `2ea73c5`). The only file both sides
  changed is `pyproject.toml`, in separate hunks: an optional extra and dev dependency on the branch,
  a `references` package mapping on main.
- `uv lock --check` passes on the merged tree.
- Main's changes are confined to diagrams, render, serve, commands and verbs_bundle. It does not touch
  `runner`, `graph`, `ledger`, `schema`, `config` or `cli`, which the branch depends on.
- Default `backend` is `yaml`. Every `pim` action except `binding` and `convert` refuses with
  `backend-disabled`. `pydantic` is in an optional extra and the dev group, and the binding is not
  a hard dependency. Existing users are unaffected.

## Test results

| Run | Result |
| :-- | :-- |
| Branch worktree, `pytest -m 'not slow'` (sibling `../pim` binding found) | 443 passed, 9 deselected, 0 skipped |
| Merged tree (2ea73c5), `MOMOTRON_PIM_REQUIRE=1`, `MOMOTRON_PIM_CHECKOUT=../pim` | 496 passed, 12 deselected, 0 skipped |
| Merged tree, PIM test files only, no binding (env unset, no sibling checkout) | 6 passed, 56 skipped (clean skip messages), rc 0 |

`slow` tests (network, installer, browser) were not run.

## Merge and validation plan

1. Fix the HIGH finding on the branch. Derive checks, working_dir and result_path from PIM state
   (or verify a packet digest). Add a tampered-packet regression test for both plan tasks and
   process occurrences.
2. Address or document the freeze findings: re-read mode per operation or take a lock, and make
   freeze resumable.
3. Rebase or merge onto 3b1c419. Resolve `pyproject.toml` by keeping both hunks, then run `uv lock`
   and `uv lock --check`.
4. Validate:
   - `MOMOTRON_PIM_REQUIRE=1 MOMOTRON_PIM_CHECKOUT=<pim> uv run pytest -m 'not slow'` (expect ≥ 496
     plus new tests).
   - A no-binding run (expect clean skips).
   - `uv run pytest -m slow` for installer and render coverage on the merged tree.
   - `ruff check`.
5. Smoke test the CLI on a scratch copy: `momotron pim init/next/submit/status/freeze` with the
   research fixture, and confirm `backend=yaml` refuses `pim next`.
6. Merge only with operator approval. Do not push or deploy as part of review.
