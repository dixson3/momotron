# Repair contract: supervised-execution-repair-1

This plan is the first repair successor of `supervised-execution` (definition digest
`c44fc3203fb9bff5d77b96eecb5a4c2c58bd56bb9752bf918be4a40bb6337e70`). The predecessor is
immutable blocked history. Its ledger is not reused, edited or replayed. This file adds to
`execution-contract.md`; every other section of that contract still applies.

## Provenance (not successor results)

The predecessor runner accepted `lifecycle-safety`, `planning-inputs` and `adapter-identity`
(checkpoints in `references/predecessor/accepted-checkpoints/`). Its independent
`safety-acceptance#1` returned FAIL (F1, F2 medium; F3 low); evidence and the reviewer's probe
scripts are in `references/predecessor/failed-safety-acceptance/`. No task here reports those
nodes as successful again.

Definition reviews 1-5 of this successor hardened bespoke evidence parsers
(`check-repair.py`, its self-test, exact log formats, before/after artifact chains). On operator
instruction (`references/repair-request.md`, criteria change of 2026-11-15) those gates are
removed from active acceptance as over-fitted; they are archived in
`references/archive/review-1-5-gates/` with the review history in `reviews/`.

## Assigned repairs (task `safety-repair`)

- **F1** `planning.py` `cancel`, `revise`, `adopt` refuse while a publication is pending or an
  unresolved publication conflict exists (`L.publication_block`), before any ledger or
  definition change. The conflict message names only the recovery that works (restore the
  preserved `old/` copy, then `recover --action retry|fail` on the publish attempt). After
  recovery lifts the block, they work as before.
- **F2** `AcpxAdapter.cancel` signals a process group only when the receipt was recorded on this
  host and the pid is still the launched process (fingerprint recorded at launch, e.g. process
  start time and process group, compared at cancel). Foreign, relocated, mismatched, reused or
  unknown receipts are not signalled; the attempt is still marked interrupted, and the result
  reports `signalled: false` with the reason. Legitimate local cancellation still works.
- **F3** `AcpxAdapter.status` reports `process_alive` only under the same verification, else
  `null` with a reason.
- **Enabling change**: `pyproject.toml` `[tool.ruff] extend-exclude = ["Momotron", ".momotron"]`.
  Plan bundles are data; reviewers' fixture scripts saved as review evidence there are not
  application code and must not be edited. Application code and tests stay linted.
- Update SPEC.md (014.c1, 008.d1) and docs/architecture.md. No other behavior changes.

## Acceptance (good enough)

`safety-repair` adds small direct behavioral tests:

- F1: in `tests/test_planning_safety.py`, cancel/revise/adopt are refused under a pending and
  under a conflicted publication with ledger revision and definition digest unchanged, and the
  same operations work on a non-conflicted lifecycle (including after recovery).
- F2/F3: in `tests/test_acpx_sessions.py`, using mocks and disposable subprocesses the test
  itself starts and kills (never unrelated processes): foreign-host, mismatched-fingerprint and
  unknown receipts are not signalled and not reported alive; a legitimately owned local process
  is cancelled.

Gates: those test files, the related existing suites, the full suite and `ruff check .`. Then
one fresh independent code review (`safety-acceptance`) of the actual patch, the direct tests
and raw test output, following `plan-assets/review-policy.md`. A blocking finding must be
demonstrated (a reproducible failure), not a speculation that a worker could fabricate
evidence. The predecessor probes may be used as reference but are not a required gate.

Broader end-to-end, live-provider, performance, context/cache and soak behavior is deferred to
the separately authorized live trial (`plan-assets/deferred-live-cases.md`).

## Stop policy

`safety-acceptance` and `final-acceptance` allow one attempt each. The schema's minimum rework
budget is 1, so the executing session enforces this: a failed acceptance is submitted and
blocked, never re-dispatched. A real defect found there follows the repair-successor policy; it
is not waived.
