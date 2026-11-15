# Checkpoint: probe-fix (product:probe-fix#1)

## Change (probe-fix.patch; pre-edit copies in pre-flat/)
- advisor.py: new `_run_backend` returns (raw, error, exit code); `_invoke` keeps its contract
  for `advise`. `probe` now certifies only when the backend completed: exit 0, no backend error,
  and output parseable as `{"proposals": [...]}` (via the existing `_parse`); only then are the
  canary results trusted. Timeout, crash, non-zero exit, missing, malformed or wrong-shape output
  set `backend_error`, `completed: false`, `certified: false`. `capability` reports
  "probe did not complete: <error>" for such records.
- tests/test_controller_supervision.py: 7 new tests (6 incomplete-backend cases fail closed,
  including `advise` staying rules-only; a completed denying backend is certified).
- SPEC.md REQ-MOMO-018.b and docs/architecture.md "Advisory controller" updated.

## Commands (actual exit codes)
- Reviewer B1 probe (`probe_advisor_reviewer.py -k never_completed`) before fix: exit 1, 2 failed
  (baseline-reviewer-probe.log); after fix: exit 0, 2 passed (post-reviewer-probe.log).
- New tests against a scratch copy with the pre-fix advisor.py: exit 1, 7 failed (pre-fix-regressions.log).
- `uv run pytest -q tests/test_controller_supervision.py`: exit 0, 21 passed
- `uv run pytest -q`: exit 0, 390 passed
- `uv run ruff check .`: exit 0
- `uv run pytest -q tests/test_installation.py`: exit 0, 4 passed

## Follow-ups retained (nonblocking / deferred, untouched)
N1 advisor call counter lost update; N2 `trial reserve` without reservation ID; N3 wording-only
policy tests; D1 live cases L1-L6; D2 power-loss durability; D3 Python 3.12 not available locally.
The reviewer probe file's N1 test still fails by design (N1 is not fixed here).

## Next
final-acceptance (fresh independent reviewer).
