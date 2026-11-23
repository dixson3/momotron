# Supervised execution — repair successor 1

Status: **draft successor; requires review and approval before execution.**

Predecessor `supervised-execution` (digest `c44fc320…`) completed `lifecycle-safety`,
`planning-inputs` and `adapter-identity`, then failed independent `safety-acceptance` on two
medium findings (F1 publication-conflict refusal for cancel/revise/adopt; F2 acpx cancel
signalling an unverified pid) and one low (F3 status host check). The predecessor is immutable
blocked history; its evidence is provenance under [references/predecessor/](references/predecessor/).

## Changes from the predecessor definition

| Change | Reason |
| --- | --- |
| The three implemented safety tasks are replaced by one `safety-repair` task | Their code is already in the checkout; only F1–F3 need work ([repair contract](plan-assets/repair-contract.md)) |
| `safety-acceptance` depends on `safety-repair` and must review all of contract sections 1–3 | Fresh verdict on the whole safety area, not only the repairs |
| Acceptance reviewers get `allowed_operations: [read-bundle, write-artifacts]` | Predecessor observation: reviewers inherited `edit-working-dir` |
| Criteria C1 and C3 trace to `safety-repair`; C2 to `safety-acceptance` only | Keeps every criterion traced to an existing step |
| `safety-repair` checks run the six named F1–F3 regression tests, `plan-assets/check-repair.py repair` (before/after probe evidence), the full suite and lint | Review-1 red-team RT1/RT4: success must be able to fail without the repair |
| `safety-acceptance` adds `check-repair.py acceptance` (F1–F3 resolved, sections 1–3 coverage, probes rerun) and the predecessor's broader suites | Review-1 RT2/RT3/RT4 |
| Acceptance records carry residual `severity` plus `predecessor_severity`; probe logs need exit codes, explicit refusals and `signalled: False`; tree baseline must cover the reviewed files | Review-2 red-team RT2-1..RT2-8 ([revision request](reviews/revision-request-review-2.md)) |
| `check-repair.py` reads only sha256 lines; `check-repair-selftest.py` runs as a check; the post-review formatter drift and allowed probe-harness wrapping are documented; C2 is verified by `safety-acceptance` and `final-acceptance` | Review-3 red-team RT3-1..RT3-4 ([revision request](reviews/revision-request-review-3.md)) |
| F1 refusals must carry a publication-exclusion code; `check-repair.py probes` runs the saved probe copies at both safety nodes; retries reuse the earliest baseline; named tests run with `-p no:skipping`; C3 is verified by `safety-acceptance` | Review-4 red-team RT4-1..RT4-7 (route pass; medium concerns fixed before approval) |
| `pyproject.toml` excludes plan bundles from ruff (enabling change); `probes` runs the unmodified predecessor probes; `junit` verifies the six named tests passed and none skipped; retries must copy attempt 1's baseline; probe checks need distinct logs | Review-5 red-team RT5-1..RT5-5 ([revision request](reviews/revision-request-review-5.md)) |

All remaining tasks (`progress-events` through `final-acceptance`, except `final-acceptance`'s reviewer permissions), their checks, the
execution contract and the `supervised-live` evaluation process with its authorize-live and
rollout gates are unchanged. Live trial and rollout remain unauthorized.

The schema's minimum rework budget is 1, so the one-attempt rule for acceptance nodes is
enforced by the executing session: a failed acceptance is submitted and blocked, never
re-dispatched, and a failure of this successor's acceptance stops for the operator.

## Simplification after review-5 (operator criteria change, 2026-11-15)

Reviews 1–5 kept hardening repair-specific evidence parsers. On James Dixson's instruction
("we are over-fitting"), the active gates were simplified:

- **Removed from acceptance** (archived, not erased, in
  [references/archive/review-1-5-gates/](references/archive/review-1-5-gates/)): `check-repair.py`,
  `check-repair-selftest.py`, exact probe-log formats, before/after artifact chains, junit
  case counting, tree-baseline comparison, runner-executed probe gating.
- **Kept**: direct behavioral regression tests for F1–F3, the related suites, the full suite and
  `ruff check .` at `safety-repair`; the frozen `check-evidence.py review` and one fresh
  independent code review at `safety-acceptance`.
- **Added**: [review-policy.md](plan-assets/review-policy.md) (BLOCKING / NONBLOCKING / DEFERRED,
  proportionality, bounded loop), a small `review-policy` task that ships it in the Momotron review
  process and docs (criterion C9), and [deferred-live-cases.md](plan-assets/deferred-live-cases.md)
  for the human-authorized live trial.
- One fresh definition review is allowed after this simplification; if it cannot pass, execution
  stops for the operator.
