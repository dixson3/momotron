---
type: Review
okf_spec: MOMOTRON-PLAN
description: Independent red-team review (review-3, attempt 1) of candidate supervised-execution-repair-1. Route revise; one high concern, because the repair-evidence check rejects a correct tree baseline.
---

# Red-team review 3-1: supervised-execution-repair-1

Route: **revise** (1 high, 0 medium, 3 low). Conformance dependency: 0 concerns, verdict pass.

## Method

- Diffed `plan.yaml` against the predecessor `supervised-execution/plan.yaml`. The three
  implemented tasks (`lifecycle-safety`, `planning-inputs`, `adapter-identity`) are replaced
  by `safety-repair`. `safety-acceptance` gains the repair contract, an explicit
  `allowed_operations` (`read-bundle`, `write-artifacts`), more suites and the
  `repair-acceptance` check. `final-acceptance` gains the same `allowed_operations`. Criteria
  C1/C3 now cite `safety-repair`. A `successor_of` block is added. All other steps, checks,
  `authorize-live`/rollout branches and process references differ only in line wrapping.
- Byte-compared with the predecessor: `execution-contract.md`, `evidence-format.md`,
  `check-evidence.py`, both roles, `processes/supervised-live/*`, `processes/closure.yaml`,
  `processes/planning-review/process.yaml` and `plan-assets/live-process/process.yaml`. All are
  identical.
- Built synthetic fixtures in a temp dir and ran `check-repair.py repair`,
  `check-repair.py acceptance` and `check-evidence.py review`. The generator and the
  correct-case log are in this attempt's `artifacts/` (`make_fixtures.py`,
  `checker-runs.log`).
- Negative cases, each rejected as intended: a baseline that does not reproduce F1, a post log
  still showing `adopt: ALLOWED`, the victim process `KILLED` after the fix, a crashed probe
  (`exit_code: 1`), an unresolved F1, missing `coverage.section-2`, a new medium finding
  (rejected by `check-evidence.py review`), a cancel-probe log that shows the kill, and a
  missing cancel-probe check.
- The reviewed-tree hashes in `tree-identity.txt` were compared read-only against the current
  checkout (`shasum -a 256 -c`).

## Prior concerns (RT2-1 to RT2-8)

RT2-1 to RT2-4 and RT2-6 to RT2-8 are addressed as `revision-request-review-2.md` describes.
A single correctly shaped `acceptance.json` (per-predecessor findings with
`predecessor_severity` and residual `severity: info`, three `coverage` sections, one check
per probe with local logs) passes both `check-repair.py acceptance` and `check-evidence.py
review`. The RT2-5 fix introduced RT3-1 below.

## Concerns

| id | severity | evidence (file / key) | suggested resolution |
| --- | --- | --- | --- |
| RT3-1 | high | `plan-assets/check-repair.py` `repair()` derives required paths with `ln.split(None, 1)[1]` for every two-token line of `references/predecessor/failed-safety-acceptance/tree-identity.txt`. That file ends with environment lines `uv 0.13.7 (316c827e0 2026-11-03 aarch64-apple-darwin)` and `Python 3.13.11`, so `0.13.7 (316c827e0 …)` and `3.13.11` become required "paths". A `tree-baseline.txt` that follows `repair-contract.md` ("`sha256  path` lines (`shasum -a 256` format, repository-relative paths) … covering at least every path in tree-identity.txt") fails deterministically: `FAIL: tree-baseline.txt lacks reviewed files: ['0.13.7 (316c827e0 2026-11-03 aarch64-apple-darwin)', '3.13.11']` (artifacts/checker-runs.log). It passes only if the worker pads the baseline with non-shasum lines that copy the tool versions, which contradicts the stated format. A correct repair therefore cannot pass `steps[safety-repair].checks[repair-evidence]`, and with `rework.max_cycles: 2` the node either blocks or is pushed toward non-conforming evidence. | In `check-repair.py`, take expected paths only from lines matching `^[0-9a-f]{64}\s+(\S.*)$`, and parse `tree-baseline.txt` the same way. Alternatively, state in `repair-contract.md` that the environment lines must be reproduced verbatim, but the regex fix is cleaner. Add a fixture for this case. |
| RT3-2 | low | The bound checkout already differs from the reviewed tree: `shasum -a 256 -c` on the 15 hash lines of `tree-identity.txt` reports FAILED for `skills/momotron/scripts/momotron_lib/planning.py`, `tests/test_planning_inputs.py` and `tests/test_acpx_sessions.py` (mtime 2026-11-14 21:24, after the reviewer's probe runs). `skills/` and `tests/` are untracked in git, so the recorded commit `b5727889…` does not identify the tree and the drift cannot be attributed. `repair-contract.md` makes drift report-only ("reported in the checkpoint"), and `safety-acceptance` is not told to examine it. planning.py is the F1 target file. | Require `safety-repair` to return failed, rather than only note the drift, when it touches F1/F2 target files (`planning.py`, `adapters_ext.py`) or the named test files and the cause cannot be explained. Require `safety-acceptance` to record the drift list from `tree-baseline.txt` in `acceptance.json` and review it. |
| RT3-3 | low | Probe steps after the F1 calls were exercised only in the defective state. `probe_conflict_revise.py` calls `A.run(b, cfg=cfg, max_steps=1)` unguarded after cancel/revise. `probe_conflict_followup.py` runs `recover`/`run` after cancel and adopt. Once cancel is refused, the run stays `active` rather than `cancelled`, so these calls follow a different path and may raise. The contract requires every probe to exit 0 and allows adapting "only harness details … never the scenario". It is ambiguous whether wrapping a now-raising later call in `try_` counts as harness or scenario. | State that later calls whose preconditions changed because of the fix may be wrapped in the probe's existing `try_` helper, with the required output lines (`<label>: refused`, victim line, `cancel() result:`) left unchanged. |
| RT3-4 | low | `plan.yaml` `criteria[C2].verified_by` drops `planning-inputs` without a replacement and now lists only `safety-acceptance` (the predecessor listed `planning-inputs`, `safety-acceptance`). C1/C3 both kept a task verifier and `final-acceptance`. `final-acceptance`'s description says "verify every criterion", so C2 is still covered in practice. | Add `final-acceptance` to C2 `verified_by`, or accept and note it in the resolutions. |

## Other attack points examined (no concern raised)

- **Success without fixing F1/F2/F3.** `safety-repair` needs named regression tests by node ID
  (pytest fails on a missing ID), a reproducing baseline, and a post log showing refusals, the
  victim `alive` and `'signalled': False`. The worker writes its own logs, so they can be
  fabricated. That is mitigated by `safety-acceptance`, which reruns the probes, runs
  `check-repair.py acceptance` on the reviewer's own probe logs, and requires residual severity
  `info` per predecessor finding. The remaining weaknesses are the documented structural limits:
  coverage text and the truth of `resolved` cannot be machine-judged.
- **Review of sections 1-3.** Required by the description and by the `coverage` keys. The
  `remediation-tests` check runs the section 1-3 suites and more.
- **Remaining original work.** Tasks from `progress-events` onward, checks, criteria text,
  `authorize-live` and rollout gates, the execution contract and the evidence format are
  unchanged. No scope expansion was found. The repair is limited to F1-F3 with "No other
  behavior changes".
- **Reviewer permissions.** `allowed_operations` narrows both acceptance reviewers to
  `read-bundle` and `write-artifacts`. Test caches are explicitly exempt.
- **Stop policy.** `max_cycles: 1` is the schema minimum. One-attempt enforcement relies on
  the executing session, and this is stated in `repair-contract.md` "Stop policy" and
  `references/repair-request.md`. It is consistent with the operator instruction.
- **Machine-specific paths.** None in `plan.yaml`, `plan.md`, `plan-assets/` or
  `processes/`. The checks use `{bundle}`/`{artifacts}`. The absolute paths in the
  predecessor's `acceptance.json` are provenance only.
- **Conformance.** The dependency pass reported 0 concerns. Nothing is left unaddressed.
