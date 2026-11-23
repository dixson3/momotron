---
type: Review
okf_spec: MOMOTRON-PLAN
description: Independent red-team review (review-5, attempt 1) of the supervised-execution-repair-1 candidate; route revise with one high, one medium and three low concerns.
---

# Red-team review 5-1: supervised-execution-repair-1

Route: **revise** (1 high, 1 medium, 3 low). Conformance dependency
(`reviews/conformance-20261115T161802383317Z.md`): 0 concerns, verdict pass.

Commands and outputs are in
`execution/attempts/review-5@review~red-team#1/artifacts/red-team-fixtures.log`. Fixture scripts
were kept outside the repository.

## Scope of what was checked

- Semantic diff of `plan.yaml` against the predecessor `supervised-execution/plan.yaml`. The three
  implemented tasks are replaced by `safety-repair`. `safety-acceptance` now depends on it and gains
  checks, the repair-contract attachment and `allowed_operations`. `final-acceptance` gains
  `allowed_operations`. C1-C3 `verified_by` is retraced. `progress-events` through `evaluation` are
  byte-identical in meaning. `processes/` and the original plan-assets are unchanged; only
  `check-repair.py`, `check-repair-selftest.py` and `repair-contract.md` are added. No scope
  expansion, no weakened remaining check or criterion, and live gates are intact. No machine-specific
  paths appear in plan.yaml, plan-assets or processes.
- `check-repair-selftest.py <bundle>`: 24/24 cases as expected.
- Unmodified predecessor probes, run through `check-repair.py probes` on the current checkout, still
  reproduce F1 (adopt/cancel/revise ALLOWED) and F2 (unrelated process KILLED rc=-15). The checker
  fails as required.
- Review-4 concerns: RT4-1 resolved (`REFUSED` requires a publication code). RT4-3 resolved by the
  retry rule. RT4-4 resolved in the known-drift paragraph. RT4-5 resolved (duplicate sections and
  combined checks rejected, `predecessor_severity` pinned, empty evidence rejected). RT4-6 resolved
  (C3 traces to `safety-acceptance`). RT4-7 partly resolved (see RT5-3). RT4-2 partly resolved (see
  RT5-2).

## Concerns

| id | severity | evidence | suggested resolution |
|----|----------|----------|----------------------|
| RT5-1 | high | `plan.yaml` `safety-repair.checks.lint` and `.full-suite`; the same checks are inherited at `integration` and `final-acceptance`. `pyproject.toml` `[tool.ruff]` has no exclude. `tests/test_cli.py::test_ruff_clean` runs `uv run ruff check .`. The bundle lives inside the bound repository at `Momotron/supervised-execution-repair-1/`. Today `uv run ruff check .` reports 20 errors, all in earlier red-team fixture files: `execution/attempts/review-3@review~red-team#1/artifacts/make_fixtures.py` (6) and `review-4@review~red-team#1/artifacts/red-team-fixtures.py` (14). `ruff check skills tests` passes. `pytest -q` fails only on `test_ruff_clean`; 293 others pass. A correct repair therefore fails both `lint` and `full-suite`. The worker cannot fix this: those files are protected other-attempt paths, and the repair contract says "No other behavior changes". The task can never succeed as written. Any future `.py` artifact under `execution/attempts/*/artifacts/` (including the required `probes/` copies) is linted the same way. | Make the check outcome independent of bundle artifacts before execution, and record the decision in the plan. Option A: authorize, in `repair-contract.md`, adding `extend-exclude = ["Momotron", ".momotron"]` to `[tool.ruff]` in `pyproject.toml` as an in-scope change, and say the acceptance reviewer verifies it. Option B: the operator relocates or excludes the review fixtures before running. Changing only the plan's lint argv to `ruff check skills tests` is not enough, because `test_ruff_clean` inside `full-suite` still runs `ruff check .`. Add a selftest or preflight note that lint is green on the bound tree apart from the repair. |
| RT5-2 | medium | `plan-assets/check-repair.py` `probes()`; `repair-contract.md` "Adapted probe copies" and the safety-acceptance paragraph; `check-repair-selftest.py` case "probes positive". `probes` runs whatever files sit in `<artifacts>/probes/`. It takes no `<bundle>` argument and never compares the copies with the predecessor originals. My fixture used four copies that only print the expected after-repair lines; on the **unrepaired** checkout it returned `probes evidence ok`, exit 0. The selftest's own positive case is such an echo script. So the contract's claim that "the worker-written log is therefore not the only evidence" does not hold mechanically. At `safety-acceptance`, the reviewer's own copies are also checked by no one. The unmodified originals run cleanly on the current checkout (exit 0 each), so in the common case no adaptation is needed. | Pass `{bundle}` to `probes` and run the predecessor originals from `references/predecessor/failed-safety-acceptance/` by default. Accept a copy only when it differs from the original by allowed edits, either (a) mechanically: every non-import line of the original is present unchanged, or wrapped in `try_(…)`; or (b) with a unified diff the checker writes into `runner-probes.log`, plus a required acceptance `coverage` entry judging each hunk. Change the selftest so an echo copy FAILS, and add a positive case that uses the real originals or an allowed `try_` wrap. |
| RT5-3 | low | `plan.yaml` `safety-repair.checks.named-regressions` (`-p no:skipping`); `repair-contract.md` "A test must not skip itself at run time". `-p no:skipping` neutralises markers. However, a test that calls `pytest.skip()` at run time still reports `1 skipped`, exit 0 (verified). A named F2 test that skips, for example "no ps available", passes the check vacuously. | Add `-rA` and make the check fail on any skip. For example, run the six IDs through a small mode of `check-repair.py` that requires pytest's summary to read exactly `6 passed`, or use `--junitxml` and assert zero skipped. |
| RT5-4 | low | `check-repair.py` `repair()`; `repair-contract.md` "Retries". The checker does not tie `baseline-probes.log` or `tree-baseline.txt` to this run. A baseline stitched from the predecessor's saved `probe-*.log` files, plus hash lines copied from `tree-identity.txt`, passes `repair` (verified). The retry rule ("copy from the earliest attempt … `# copied from <attempt id>`") gives no path for the earlier attempt's artifacts and is not checked. | Name the source location (`execution/attempts/<run>@safety-repair#1/artifacts/`). When the `# copied from` header is present, have `repair` compare the two files byte-for-byte with that attempt's copies. Otherwise require `tree-baseline.txt` to include at least one hash that differs from `tree-identity.txt` (the three known-drift files), which shows it was taken from the current tree. |
| RT5-5 | low | `check-repair.py` `acceptance()`; `repair-contract.md` ("a local log holding that probe's output"). Four probe checks that all point to one shared log, with coverage values of `"x"`, pass (verified). Coverage truthfulness is a declared structural limit. Shared logs are not, and they weaken the per-probe attribution the contract describes. | Require four distinct `log` paths, and require each log to contain only that probe's section (or no `### ` header for another probe). Optionally require each coverage entry to name at least one existing repository path. |

## Answers to the attack questions

- **Repair or acceptance passing without F1-F3 fixed:** at `safety-repair`, the probe checks
  (RT5-2), the named tests (RT5-3) and the logs can all be satisfied without the code being fixed.
  The independent `safety-acceptance` reviewer is the remaining barrier. Its probe check has the
  same weakness, so the acceptance verdict rests on reviewer honesty, together with the
  remediation suites and `check-evidence.py review`. Once RT5-2 is fixed, an unrepaired checkout
  cannot pass `probes` (fixture 2 shows the originals fail closed).
- **Every check can fail:** yes. Selftest negatives, plus my fixtures for crashed probes, wrong cwd
  and unrepaired output.
- **Correct repair and correct review pass all checks together:** not currently, because of RT5-1.
  Apart from RT5-1, yes: the originals' output format matches the regexes, and the selftest's
  positive cases, built from real predecessor files, pass.
- **Reviewer permissions:** `allowed_operations: [read-bundle, write-artifacts]` on both acceptance
  nodes, and the reviewer role forbids source edits. The cache exemption is stated. Adequate.
- **Stop policy:** `rework.max_cycles: 1` still technically allows a re-dispatch, and the
  executing session is required to enforce single-attempt acceptance. This is unchanged from the
  predecessor and stated in the contract, so it is not raised as a new concern.
