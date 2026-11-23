---
type: Review
okf_spec: MOMOTRON-PLAN
description: Independent red-team review (review-2, attempt 1) of supervised-execution-repair-1, the first repair successor of supervised-execution. Route revise; one high concern.
---

# Red-team review: supervised-execution-repair-1 (review-2 #1)

Route: **revise**. One high-severity concern remains (RT2-1).

## Method

- Read the packet, `plan.yaml`, `plan.md`, `plan-assets/repair-contract.md`, `check-repair.py`,
  `check-evidence.py`, `evidence-format.md`, `execution-contract.md`, the roles, the
  `supervised-live` process and `references/predecessor/` (the acceptance.json, probes and logs).
- Compared `plan.yaml` structurally against the predecessor's `plan.yaml`.
- Ran `check-repair.py` and `check-evidence.py` against synthetic fixtures in a scratch
  directory outside the bundle. The fixtures were built from the predecessor's logs and its
  failed `acceptance.json`.
- Read the runner's `allowed_operations` and `write_scope` (`skills/momotron/scripts/momotron_lib/runner.py`)
  to confirm the reviewer permissions.

## Diff against the predecessor (verified)

- Removed: `lifecycle-safety`, `planning-inputs`, `adapter-identity`. Added: `safety-repair`.
- `safety-acceptance`: now depends on `safety-repair`, has a broader description and an extra
  attachment, `remediation-tests` gains six suites, and the new `repair-acceptance` check and
  `allowed_operations: [read-bundle, write-artifacts]` are added.
- `final-acceptance`: only `allowed_operations` was added. Its checks are unchanged.
- `progress-events`, `supervisor`, `bounded-sessions`, `advisory-controller`, `integration` and
  `evaluation` are byte-identical in parsed form.
- Criteria text is unchanged. Only `verified_by` changed: C1 and C3 now list `safety-repair`, and
  C2 lists only `safety-acceptance`.
- `execution-contract.md`, `evidence-format.md`, `check-evidence.py`, roles, `live-process/` and
  `processes/` are identical to the predecessor. The authorize-live and rollout gates are unchanged.
- No scope expansion. Live trial and rollout remain unauthorized.
- The reviewer permissions are correct. With `allowed_operations: [read-bundle, write-artifacts]`,
  `write_scope` grants only the result path and the artifact directory, with no `edit-working-dir`.
- Machine-specific paths: none in `plan.yaml`, `plan.md`, `plan-assets/` or `processes/`. The
  `/Users/` match in `conformance.py` is a detection regex. The absolute paths under
  `references/predecessor/` are recorded provenance.

## Earlier concerns (review-1 red-team)

| id | status |
| --- | --- |
| RT1 (repair could pass without a fix) | Mostly addressed: six named node IDs, `check-repair.py repair`, full suite and lint. See RT2-3 for the remaining gap. |
| RT2 (acceptance accepts `findings: []`) | Partly addressed by `check-repair.py acceptance`. Its probe criterion does not discriminate (RT2-2), and it conflicts with `check-evidence.py` (RT2-1). |
| RT3 (F3 could stay open) | Addressed: F3 must be recorded with a `resolved` disposition. |
| RT4 (suites dropped) | Addressed. |
| RT5 (one-attempt rule exists only in prose) | Documented in the stop policy and in `plan.md`. Accepted. |
| RT6 (tree drift) | Partly addressed: see RT2-5. |
| RT7 (`plan.md` claim) | Addressed. |
| RT8 (C2 trace) | Addressed. |

## Concerns

| id | severity | evidence (file / key) | suggested resolution |
| --- | --- | --- | --- |
| RT2-1 | high | Two mandatory checks on the same `acceptance.json` contradict each other. `plan-assets/repair-contract.md` "Evidence required from `safety-acceptance`" requires one finding per predecessor finding (`predecessor: F1/F2/F3`, disposition `resolved…`). `plan-assets/check-evidence.py` `review` mode, run by `steps[safety-acceptance].checks[independent-evidence]`, rejects any finding whose `severity` is not `low`/`info`, whatever its disposition. `evidence-format.md` says only "no *unresolved* medium/high finding", and the attached predecessor `acceptance.json` records F1/F2 as `severity: medium`. A reviewer who copies that shape (F1/F2 `severity: medium`, `disposition: resolved…`) passes `check-repair.py acceptance` but fails `check-evidence.py review` with "unresolved medium/high finding" (fixture `acc1`). Under the stop policy (`max_cycles: 1`, never re-dispatched, no further successor without new authorization), a correct repair and a correct review would stop the plan on a formatting conflict. | State in `repair-contract.md` (and the `safety-acceptance` description) the exact record shape: the predecessor finding's original severity goes in a separate field (e.g. `predecessor_severity: medium`), and `severity` is the residual severity, `info` once resolved. Include a one-line JSON example. Alternatively, make the `review` severity rule disposition-aware. That edits a frozen shared checker, so the contract change is the smaller fix. |
| RT2-2 | medium | `check-repair.py` `acceptance()`: the probe requirement is "some check whose argv contains the substring `probe`, with exit code 0". The predecessor probes exit 0 when the defects are present: the predecessor's FAIL `acceptance.json` lists all four probe checks with `exit_code: 0`, and the logs end with `probe exit 0`. One probe is enough, and `["echo","probe"]` satisfies the check (fixture `acc3`). Fixture `acc2` shows that the predecessor's defect-state probe checks, relabelled, pass both checkers. The check named "predecessor probes were rerun successfully" therefore cannot tell repaired code from unrepaired code. | Require a check for each of the four probe file names, each with a local log. Apply the same post-repair rules used in `repair()` to the reviewer's own probe logs: no `adopt/cancel/revise: ALLOWED`, and the victim not killed. |
| RT2-3 | medium | `check-repair.py` `repair()` checks F1 in `post-probes.log` only by absence: `not ALLOWED_MUTATION.search(post)`. A post log where every conflict probe crashed passes, for example with an `ImportError` (fixture `C1` prints `repair evidence ok`). The conflict probes import repair-touched test helpers (`from test_planning_safety import Crash, asset_worker, crash_at, publish_ready`, `from test_planning import start`), so a refactor that breaks those imports is a likely way to get vacuous evidence. The named tests mitigate this, but the implementer writes those tests. | For each conflict probe section in the post log, require a `refused` line for each of adopt/cancel/revise and the probe's terminal `… exit 0` line. For `probe_cancel_host.py`, require a `cancel() result:` line with `signalled` false, as the contract specifies. |
| RT2-4 | low | `check-repair.py` `VICTIM` is tested with the substring `"KILLED" in v`. A truthful adapted line such as `unrelated local process after cancel: NOT KILLED (alive)` fails the post check (fixture `C2`). The contract allows harness adaptation. | Match `KILLED rc=` (the probe's actual format), or state that the victim line must stay byte-identical to the probe's original `alive` / `KILLED rc=<n>` wording. |
| RT2-5 | low | `repair-contract.md` says `tree-baseline.txt` is compared with `tree-identity.txt` and lists any difference. `check-repair.py` `repair()` only checks that the file exists (`read(artifacts / "tree-baseline.txt")`), and `tree-identity.txt` lists 18 files, not "every file under `skills/` and `tests/`". Drift from the reviewed tree can go unreported without the check failing. | Have `check-repair.py` require that every path in `tree-identity.txt` appears in `tree-baseline.txt` and that a `differences:` section exists (empty or listing paths). Or reword the contract so it does not claim a mechanical comparison. |
| RT2-6 | low | `check-repair.py` `acceptance()` accepts any non-empty string for `coverage.section-N`, and any disposition starting with `resolved` (`"resolved? not checked"` passes, fixture `acc3`). This is structural by design, and the independent reviewer is the substance, but the contract presents these as checked evidence. | Accept with a note, or require the coverage entries to name the probes and test files reviewed. |
| RT2-7 | low | F3 has no before/after mechanical evidence at `safety-repair`. Only `test_f3_status_process_alive_requires_verification` covers it, and `probe_cancel_host.py` prints `probe()`, not `status()`. | Optionally add a `status()` line to the post-repair cancel-host run, or accept the named test as sufficient for a low finding. |
| RT2-8 | low | The `safety-acceptance` reviewer runs in `cwd: repo` without `edit-working-dir`, yet must run pytest and the probes there. These write `.pytest_cache/` and `__pycache__/` into the checkout. The contract also asks the reviewer to confirm "no working-directory edits". | Tell the reviewer to run with `PYTHONDONTWRITEBYTECODE=1` and `-p no:cacheprovider` (or to copy the probes into `artifact_dir`), or state that cache files are exempt. |

## Answers to the specific attack questions

- **Can `safety-repair` succeed without F1/F2/F3 fixed?** Only if the implementer writes weak
  named tests and the post-probe evidence is vacuous for F1 (RT2-3). F2 needs an explicit
  not-killed victim line, so its post evidence cannot be empty.
- **Can `safety-acceptance` succeed without the fix and the sections 1-3 re-review?** The probe and
  coverage checks do not discriminate (RT2-2, RT2-6). Success then rests on the independent
  reviewer's verdict plus the runner-run suites, which include the named tests. Separately, a
  correct acceptance can fail spuriously (RT2-1).
- **Are the node IDs and evidence formats unambiguous?** The node IDs are. The finding-record
  severity is not (RT2-1), and neither are the victim wording (RT2-4) and the probe invocation
  (`PYTHONPATH=skills/momotron/scripts:tests`, given only in probe comments).
- **Were remaining requirements weakened?** No (see the diff section).
- **Scope expansion, live gates, machine-specific paths:** none found.
- **Conformance:** the dependency pass reported 0 concerns. Nothing is left unaddressed from it.
