# Momotron ← PIM backend merge: validation

- Worktree: `/Users/james/workspace/dixson3/momotron-pim-merge`, branch `integrate/pim-backend`
- HEAD `eaa4a69` (main); MERGE_HEAD `296cc44`
- Candidate: `git merge --no-ff --no-commit 296cc44`. It merged without conflicts (only `pyproject.toml` needed an auto-merge). The merge is **uncommitted**.
- The repo has no AGENTS.md/CLAUDE.md. `.pi/settings.json` only configures skills.

## Tests (full pytest)

Command: `MOMOTRON_PIM_REQUIRE=1 MOMOTRON_PIM_SITE=/Users/james/workspace/dixson3/pim/target/pim-py/site uv run --frozen pytest -v -rs` in a scratch venv (`UV_PROJECT_ENVIRONMENT`), CPython 3.13.11.

- **508 collected, 508 passed, 0 failed, 0 skipped, 0 xfail/xpass, 0 errors** (196.27 s)
- PIM tests: all 62 ran and passed, with none skipped (`test_pim_backend` 14, `test_pim_convert` 6, `test_pim_coordination` 32, `test_pim_parity` 10). Because `MOMOTRON_PIM_REQUIRE=1` was set, a missing binding would have failed these tests, not skipped them.
- Log: `/tmp/momotron-pim-merged-tests.log`

## Lint: `/tmp/momotron-pim-merged-lint.log`

- `ruff check .`: **passed** ("All checks passed!", exit 0)
- `git diff --cached --check HEAD` and `git diff --check`: **clean** (exit 0)
- `ruff format --check .`: **fails** with 27 files to reformat. This check is not a gate in this repo: the same command fails on main `eaa4a69` (19 files) and on `296cc44` (31 files). The merge did not cause it. Several of the new PIM modules (e.g. `pim_backend.py`) are unformatted.
  - Suggested fix, if you want it, as a separate commit after the merge: `uv run ruff format skills tests`. I made no change here.

## Packaging

- `uv build --wheel` succeeded and produced `momotron-0.1.0-py3-none-any.whl` (111 entries).
- Metadata: `Requires-Dist: pyyaml>=6.0`; `Provides-Extra: pim` → `pydantic<3,>=2`. PIM is optional.
- I installed the wheel alone into a clean scratch venv with no `pim` and no `pydantic`, then ran with `MOMOTRON_PIM_SITE` unset:
  - `import momotron_lib.cli, pim_backend, pim_convert, verbs_pim`: OK
  - `momotron --help` exit 0 (lists the `pim` and `diagrams`/`render` verbs); `momotron version` exit 0; `momotron pim --help` exit 0
- Wheel contents vs source:
  - All 75 tracked skill files (SKILL.md, agents, schemas, templates, processes, assets, examples, references) are present under `momotron_lib/_skill/`, with 0 missing and 0 differing byte-for-byte.
  - All tracked `momotron_lib/*.py` files are identical in the wheel, including the new `pim_backend.py`, `pim_convert.py` and `verbs_pim.py`.
  - The EDN files `processes/research/process.edn` and `processes/research/examples/plan-with-research.edn` are included.
  - The renderer assets `assets/render.css` and `assets/render.js` are included unchanged.

## Not done / out of scope

- I did not rebuild or edit PIM. I touched no live stores, global installs, or PIM checkout.
- I made no commits, pushes or application-code edits.
- I did not cross-check against the separate read-only review.

## git status (candidate, staged)

```
## integrate/pim-backend   (MERGE_HEAD 296cc44)
A  docs/pim-backend.md
M  pyproject.toml
A  skills/momotron/processes/research/examples/plan-with-research.edn
A  skills/momotron/processes/research/process.edn
M  skills/momotron/schemas/config.schema.json
M  skills/momotron/scripts/momotron_lib/cli.py
M  skills/momotron/scripts/momotron_lib/config.py
A  skills/momotron/scripts/momotron_lib/pim_backend.py
A  skills/momotron/scripts/momotron_lib/pim_convert.py
M  skills/momotron/scripts/momotron_lib/schema.py
A  skills/momotron/scripts/momotron_lib/verbs_pim.py
M  tests/conftest.py
A  tests/pim_helpers.py
A  tests/test_pim_backend.py
A  tests/test_pim_convert.py
A  tests/test_pim_coordination.py
A  tests/test_pim_parity.py
M  uv.lock
```
