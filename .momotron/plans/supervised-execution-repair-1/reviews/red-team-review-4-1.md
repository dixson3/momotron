---
type: Review
okf_spec: MOMOTRON-PLAN
description: Independent red-team review (review-4, attempt 1) of the supervised-execution-repair-1 candidate; route pass with three medium and four low concerns.
---

# Red-team review: review-4

Route: **pass** (no high-severity concern). Conformance dependency: pass, 0 concerns.

## What was verified

- `plan.yaml` diffed semantically against the predecessor's `plan.yaml`. Only `steps`,
  `criteria`, `id`, `motivation` and the new `successor_of` differ. Steps `lifecycle-safety`,
  `planning-inputs` and `adapter-identity` are replaced by `safety-repair`. `safety-acceptance`
  gains `depends_on: [safety-repair]`, the repair contract attachment, narrowed
  `allowed_operations`, broader suites and the `repair-acceptance` check. `final-acceptance`
  changes only by narrowed `allowed_operations`. `progress-events`, `supervisor`,
  `bounded-sessions`, `advisory-controller`, `integration` and `evaluation` are byte-for-byte
  identical as parsed. `scope`, `bindings`, `epics`, `inputs` and `outputs` are unchanged.
- The following files are identical to the predecessor: `check-evidence.py`,
  `execution-contract.md`, `evidence-format.md`, both role files,
  `processes/supervised-live/*` (also identical to the predecessor's
  `plan-assets/live-process/`, which no `plan.yaml` references) and `processes/closure.yaml`.
  The live authorization and rollout gates are not weakened.
- `allowed_operations: [read-bundle, write-artifacts]` is honoured by
  `runner.allowed_operations`. It removes `edit-working-dir` from both acceptance reviewers.
- `check-repair-selftest.py <bundle>`: 15/15 cases behave as expected (log in this attempt's
  artifacts).
- Own fixtures (`artifacts/red-team-fixtures.py`, `.log`). A plain `shasum -a 256` baseline of
  the 15 `tree-identity.txt` paths, computed from the real checkout, plus realistic post logs
  (the real predecessor logs with the ALLOWED lines turned into refusals) passes `repair` mode.
  An acceptance document carrying an extra open medium finding passes `check-repair.py
  acceptance` but fails `check-evidence.py review`, which is correct.
- The probes' imports (`helpers.make_project`, `test_planning.start`,
  `test_planning_safety.{Crash, asset_worker, crash_at, publish_ready}`) still resolve in the
  current checkout. Each probe's existing `try_` helper already prints `<label>: refused
  <code>`.
- Drift: `shasum -c` against `tree-identity.txt` gives 3 mismatches (`planning.py`,
  `tests/test_planning_inputs.py`, `tests/test_acpx_sessions.py`). The application source is
  untracked in git, so the hashes are the only baseline. The contract handles the drift
  honestly: it does not claim equivalence, and it requires a fresh review of the current files.
- Review-3 RT3-1..RT3-4 are addressed (SHA-only parsing plus self-test, drift text, `try_`
  wrapping text, C2 trace).
- No machine-specific paths appear in `plan.yaml`, `plan.md` or `plan-assets/`. Nothing in the
  candidate makes the work unbounded or broadens its scope.

## Concerns

| id | severity | evidence (file, key) | suggested resolution |
| --- | --- | --- | --- |
| RT4-1 | medium | `plan-assets/check-repair.py` `REFUSED`/`repaired()`; `references/predecessor/failed-safety-acceptance/probe-conflict.log`; `planning.py` `revise`. `repaired()` accepts any `<label>: refused <anything>`. The unrepaired baseline already contains `revise: refused planning-active` (`revise` refuses an active round before it reaches any publication check). After the cancel fix, `probe_conflict_revise.py` can no longer cancel first, so its `revise` also refuses with `planning-active`. My fixture: `cancel` fixed, `revise` conflict check absent, post log `revise: refused planning-active`. Result: `repair evidence ok`. Refusals carrying an unrelated code (`not-revisable`) everywhere also pass. The reviewer is told to rerun the same probes, so the probe evidence for revise-during-conflict is masked at both nodes. The only remaining guard is the implementer-written `test_f1_conflict_refuses_cancel_revise_adopt_without_mutation` plus reviewer judgment. | Require the refusal code to be `publication-conflict` (conflict probes) or `publish-pending` for each of adopt/cancel/revise in `repaired()`, with a self-test negative case. In the repair contract, require the named conflict test to reach `revise` from a revisable state (a failed active round or a cancelled/rejected status) while a conflict exists, and to assert the code `publication-conflict`. Tell the acceptance reviewer to probe that path explicitly. |
| RT4-2 | medium | `plan.yaml` `safety-repair.checks.repair-evidence`; `repair-contract.md` "Evidence required from `safety-repair`". `post-probes.log` is written by the same worker whose repair it certifies. The runner never executes the probes. `check-repair.py repair` only parses text, so a hand-written log passes. At `safety-acceptance` the probe logs are likewise reviewer-reported. | Add a runner check (for example `check-repair.py probe <bundle>`) that runs the four frozen probes against the repaired checkout in subprocesses, writes the `### …`/`exit_code:` log itself and applies `repaired()`. Do this at `safety-repair` and again at `safety-acceptance`. The baseline necessarily stays worker-reported. |
| RT4-3 | medium | `plan.yaml` `safety-repair.rework.max_cycles: 2`; `runner.py` (a retry is a new attempt with a fresh `artifact_dir`, and the packet does not carry the node's own earlier attempts); `repair-contract.md` ("taken before any edit", "if they do not reproduce the defects, return failed"). If attempt 1 edits the checkout and then fails any check (lint, full suite), attempt 2 cannot produce a reproducing `baseline-probes.log` or a pre-edit `tree-baseline.txt`. It must either return failed, which burns the budget, or copy the earlier evidence under no stated rule. The rework budget is unusable after any edit, and evidence copying is left unregulated. This fails closed, which is why it is not high. | State the rework rule. On a retry, the worker copies `tree-baseline.txt` and `baseline-probes.log` verbatim from the earlier `safety-repair` attempt's artifact directory, records that attempt ID and the files' sha256 in the checkpoint, and does not rerun the baseline. Alternatively, capture the baseline in a separate preceding step whose artifacts reach `safety-repair` through `dependency_outputs`. |
| RT4-4 | low | `repair-contract.md` "Known drift". The paragraph names four rewritten files and says `safety-repair` "lists the differing hashes". `tests/test_adapters.py` is not in `tree-identity.txt`, so only 3 hashes can differ, and `test_adapters.py` drift is invisible to the hash mechanism. | Say so: 3 hashed mismatches are expected; `test_adapters.py` is unhashed, and the acceptance reviewer names it in `coverage`. |
| RT4-5 | low | `check-repair.py` `sections()`, `acceptance()`. Duplicate `### probe` sections overwrite (an unrepaired run followed by a repaired run passes). A single check whose argv names all four probes satisfies "exactly one check per probe" with one shared log. `predecessor_severity` is not compared with the predecessor `acceptance.json` (F3 recorded as `high` passes), and `evidence` may be empty. | Reject duplicate headers. Require four distinct checks and logs. Require `predecessor_severity` to equal the value in `references/predecessor/failed-safety-acceptance/acceptance.json` and `evidence` to be non-empty. Add self-test negatives for each. |
| RT4-6 | low | `plan.yaml` `criteria.C3.verified_by: [safety-repair, bounded-sessions, final-acceptance]`. `safety-repair` does not touch collision-safe identity or model acknowledgement. `safety-acceptance`, which reviews contract section 3, is not listed. | Trace C3 to `safety-acceptance` instead of, or as well as, `safety-repair`. |
| RT4-7 | low | `plan.yaml` `safety-repair.checks.named-regressions`. pytest exits 0 when a named test is `skip`/`xfail`, so "each must exist and pass" is not enforced for a skipped test. | Add `-rA` and `--runxfail` to the command, and state in the contract that the named tests carry no skip or xfail marker (or check the log for `PASSED` on all six). |

## Accepted limits (not concerns)

Truthfulness of `coverage` text and of `resolved` dispositions, test caches written in the
checkout, and the session-enforced one-attempt rule for acceptance nodes (the schema minimum is
1) are stated in the contract and unchanged from the predecessor's practice.
