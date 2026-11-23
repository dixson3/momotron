---
type: Review
okf_spec: MOMOTRON-PLAN
description: Independent red-team review of supervised-execution-repair-2 (attempt review-1, red-team#1), applying plan-assets/review-policy.md.
---
# Red-team review: supervised-execution-repair-2

Verdict: **pass**. No BLOCKING finding.

## Scope checked

- `plan.yaml` against the predecessor `supervised-execution-repair-1/plan.yaml` (structural diff of top-level keys, steps and criteria).
- Every asset and process file except `plan.yaml` is byte-identical to the predecessor (`cmp`): `check-evidence.py`, `evidence-format.md`, `execution-contract.md`, `review-policy.md`, `repair-contract.md`, `deferred-live-cases.md`, both roles, `processes/supervised-live/*`, `plan-assets/live-process/process.yaml`, `processes/planning-review/*`, `processes/closure.yaml`.
- `plan.yaml` changes: `id`, `motivation`, `successor_of` (now repair-1, digest `47dd6999…`, `repairs: '2'`); steps reduced to `probe-fix`, `final-acceptance`, `evaluation`; `final-acceptance` gets new `depends_on`, attachments and description; criteria `verified_by` lists remapped. Criteria text is unchanged. The `evaluation` step is unchanged.
- The B1 evidence (`references/predecessor/failed-final-acceptance/`), checked against the current `skills/momotron/scripts/momotron_lib/advisor.py` and `tests/test_controller_supervision.py` (read-only).

## Answers to the review questions

- **Can a correct fix satisfy `probe-fix`?** Yes. The existing denying `SAFE` backend writes `{"proposals": []}` and exits 0, so it stays certified. `HOSTILE` still creates canaries, so it still fails. `test_outage_or_garbage_records_no_effect` calls `probe` before it sets `FAKE_ADVISOR`, so the hang and malformed modes do not affect the probe. The checks are pytest on that file, the full suite and `ruff check .`. A correct fix with the new tests can pass all three.
- **Can its checks fail without the fix?** Only if the worker adds the regression tests. The unrepaired code passes the current suite (383 passed in the predecessor). See R1.
- **Does `final-acceptance` verify B1 against real code?** Yes. Its description requires verification against the real code and tests, with the predecessor probe as reference. It runs as a fresh independent reviewer under `review-policy.md`. `check-evidence.py review` requires verdict PASS and no medium/high finding: run against the predecessor FAIL record, it exits 1 ("independent review did not pass").
- **Were evaluation, gates or criteria weakened?** No. `supervised-live` is byte-identical: the `authorize-live` and `rollout` gates are present, and a reject skips live work. The `evaluation` step and all criteria texts are unchanged.
- **Do all criteria trace to existing steps?** Yes. Every `verified_by` entry is `probe-fix`, `final-acceptance` or `evaluation`. C1–C9 all include `final-acceptance`, and C8 keeps `evaluation`.
- **Are there machine-specific paths?** None in `plan.yaml`, `plan.md`, `plan-assets/` or `processes/`; the only `/Users/` hit is the conformance regex. The reference probe has one hard-coded path (R2).
- **Conformance:** the pass is clean, with 0 concerns (`reviews/conformance-20261115T183855941110Z.md`).

## Findings

| id | class | severity | evidence | consequence | minimum fix |
| :-- | :-- | :-- | :-- | :-- | :-- |
| R1 | NONBLOCKING | low | `plan.yaml` `steps[probe-fix].checks` run `tests/test_controller_supervision.py`, the full suite and ruff. Those tests pass on the unrepaired `advisor.py:107` logic (predecessor `acceptance.json` B1 evidence: "the suite passes despite this"). | If the worker omits the regression tests, the runner checks for `probe-fix` stay green without a fix. `final-acceptance` covers this: its independent reviewer must verify B1 against the code with the reference probe. Under review-policy section 3, adding another check would duplicate that verification. | None required. The `final-acceptance` reviewer can record a run of the B1 probe subset (or the new regression tests) as a listed check. |
| R2 | NONBLOCKING | low | `references/predecessor/failed-final-acceptance/probe_advisor_reviewer.py` also contains `test_advisor_call_budget_lost_update_between_two_passes` (N1), which stays open by design and still fails. The file hard-codes `REPO = Path("/Users/james/workspace/dixson3/momotron")`. | If the reviewer records the whole file as a check, exit 1 from the N1 test would block PASS under evidence-format ("every exit code zero") even with B1 fixed. The hard-coded path breaks the probe in a checkout at another location. It is reference evidence, not a plan check. | The reviewer runs it with `-k test_probe_certifies_backend_that_never_completed_the_probe` from a copy with the repository root adjusted, or relies on the new regression tests. No plan edit needed. |
| R3 | NONBLOCKING | low | `repair-2-contract.md` requires "exit status 0". `advisor._invoke` runs with `check=False` and discards the return code, and `advise` uses the same function. The contract also says "No other behavior changes". | The worker must surface the return code. Changing `_invoke` without care could also change `advise` outcomes (a non-zero exit with valid output). The fix is still achievable. | The worker applies the exit-status rule in the probe path (or documents any `advise` effect). The `final-acceptance` reviewer checks this. |
| R4 | NONBLOCKING | low | The new `final-acceptance.description` drops three items from the predecessor text: "especially replay/fencing and cancellation/publication interleavings", "inspect test quality and unsafe scope expansion" and "supported-Python". It replaces them with "criteria C1-C9 still hold". | The reviewer gets less explicit guidance. Requirements are unchanged: C1/C5 still cover these topics, and Python 3.12 is recorded deferral D3. | Optional: the reviewer still inspects test quality for the new B1 tests and scope expansion in the `probe-fix` diff. |
| R5 | DEFERRED | low | `deferred-live-cases.md` L1–L6 (D1), D2 power-loss and D3 Python 3.12 are recorded in `repair-2-contract.md`. | Live acpx/provider behaviour of the probe (for example, a real backend slower than the 120 s default) is not shown in synthetic tests. | Named later check: the `evaluation` step (`supervised-live`), behind the human `authorize-live` gate. |

## Result

Route **pass**. Both steps can be satisfied by a correct fix. B1 gets genuine independent verification in `final-acceptance`. The human gates, the frozen evaluation process and the criteria text are unchanged. Each finding above is NONBLOCKING or DEFERRED.
