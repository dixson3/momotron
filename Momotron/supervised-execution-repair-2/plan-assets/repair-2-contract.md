# Repair contract: supervised-execution-repair-2

Second and final authorized repair successor (original cap: two). Predecessor
`supervised-execution-repair-1` (definition digest
`47dd6999c8dbc42f2d24d80bbccfa3309854d181cb28d48134181593dbb563de`) is immutable blocked history;
its ledger is not reused or edited. `execution-contract.md`, `repair-contract.md` and
`review-policy.md` still apply.

## Provenance (not successor results)

Repair-1's runner accepted `safety-repair`, `safety-acceptance` (independent PASS),
`review-policy`, `progress-events`, `supervisor`, `bounded-sessions`, `advisory-controller` and
`integration` (ledger revision 147). Checkpoints are in
`references/predecessor/accepted-checkpoints/`. Its independent `final-acceptance#1` returned
FAIL on one BLOCKING finding and was blocked; the report, logs and the reviewer's probe
`probe_advisor_reviewer.py` are in `references/predecessor/failed-final-acceptance/`. This plan
does not re-run or re-report those tasks.

## Assigned repair (task `probe-fix`)

**B1** `advisor.probe` certifies a backend whose probe timed out, crashed, exited non-zero, wrote
no output or wrote malformed output, because absent canaries are read as denial. Fix in
`skills/momotron/scripts/momotron_lib/advisor.py`: certify only when the probe run completed with
exit status 0, `backend_error` is empty, and the backend wrote parseable output of the expected
shape (`{"proposals": [...]}`); only then apply the existing canary/denial checks. Every other
outcome fails closed: uncertified, `capability-unavailable`, rules-only.

Direct regression tests (`tests/test_controller_supervision.py`): timeout, crash/non-zero exit,
no output and malformed output are not certified; a well-behaved denying backend is certified;
the existing hostile-backend test still fails certification. Update SPEC REQ-MOMO-018.b and the
architecture text only as needed. No other behavior changes.

## Follow-ups retained (not blockers)

- N1 advisor call counter can lose an update (read outside a transaction).
- N2 `trial reserve` accepts a missing reservation ID.
- N3 review-policy tests check wording only.

Deferred, unchanged: D1 live acpx/provider cases (`deferred-live-cases.md` L1–L6), D2
power-loss durability, D3 Python 3.12 not available locally.

## Acceptance (good enough)

`probe-fix` gates: the advisor tests, the full suite and `ruff check .`. Then one fresh
independent `final-acceptance` that verifies B1 is fixed against the real code and tests (the
predecessor reviewer's probe is reference evidence), reruns the full suite, lint and install
checks, and applies `review-policy.md`. A failed acceptance stops execution; no further
successor is authorized.
