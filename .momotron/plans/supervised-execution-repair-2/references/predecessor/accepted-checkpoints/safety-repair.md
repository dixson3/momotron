# Checkpoint: safety-repair (product:safety-repair#1)

## Changes (patch: repair.patch; pre-edit copies: pre-flat/)

- F1 planning.py: `revise`, `cancel` and `adopt` call `L.require_no_publication` first inside
  their transactions (pending publication or unresolved conflict), before building a context or
  mutating; `adopt` also checks before `bundle.validate()` reads a possibly mixed definition.
  ledger.py: the conflict message names the working recovery (restore `<dir>/old`, then
  `recover --action retry|fail`), no longer `plan adopt`.
- F2 adapters_ext.py: launch records a `process` fingerprint {pgid, started (`ps -o lstart=`)}.
  `verify_owned_process` requires this host, a pid, a fingerprint, and a live process that leads
  its own group with the recorded start time. `cancel` sends SIGTERM to the group only when
  verified; otherwise it returns `signalled: false` with `signal_reason` and still interrupts the
  attempt.
- F3: `status.process_alive` is True/False/None from the same verification (`process_check`
  gives the reason); `probe` uses it too.
- pyproject.toml: `[tool.ruff] extend-exclude = ["Momotron", ".momotron"]` with a comment. Plan
  bundles are data (they hold reviewers' fixture scripts); application code and tests remain
  linted.
- Tests: tests/test_planning_safety.py — refusal of cancel/revise/adopt with ledger revision and
  definition digest unchanged under pending and conflicted publication, then the documented
  recovery followed by normal operation; normal lifecycle without a publication.
  tests/test_acpx_sessions.py — owned local process is cancelled; foreign host, no host, no
  fingerprint and mismatched fingerprint are not signalled and not reported alive; a reused pid
  (disposable test-owned process) is not signalled; an exited process is reported not alive. The
  superseded host-only probe test was removed.
- SPEC.md 014.c1 and 008.d1, docs/architecture.md updated.

## Commands (actual exit codes)

- New direct tests against a scratch copy with the pre-repair modules: exit 1, 8 failed,
  1 passed (the passing one is the no-publication baseline test) — pre-repair-direct-tests.log.
- `uv run pytest -q tests/test_planning_safety.py tests/test_acpx_sessions.py tests/test_planning.py tests/test_adapters.py tests/test_runner.py`:
  exit 0, 119 passed — repair-regressions.log.
- `uv run pytest -q`: exit 0, 302 passed — full-suite.log.
- `uv run ruff check .`: exit 0 — ruff.log.
- An earlier full-suite run failed `test_no_runtime_file_outside_skill_tree` only because the
  pre-edit snapshot contained a `momotron_lib` directory; the snapshot was flattened (pre-flat/).

## Limitations

- Process start time comes from `ps`; if it is unreadable, cancel does not signal (the safe
  direction). A pid reused within the same second as group leader is not distinguishable.
- No live acpx run; deferred-live-cases.md L1/L2 cover it.

## Next

safety-acceptance: one fresh independent code review per review-policy.md.
