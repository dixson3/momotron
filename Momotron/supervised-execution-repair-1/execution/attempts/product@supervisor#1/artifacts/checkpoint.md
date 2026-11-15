# Checkpoint: supervisor (product:supervisor#1)

## Changes
- New `momotron_lib/supervisor.py`: lease with fencing token (`acquire`, `release`,
  `supervisor-busy`, `supervisor-fenced`); `classify`/`observe` health
  (healthy/quiet/stalled/blocked/unknown) from progress clocks with an injectable clock; `tick`
  (reports only on health change, revision-checked); `apply_action` (report, request-checkpoint,
  escalate; idempotent action IDs, token, optional expected revision); bounded foreground
  `supervise` loop with consumable stop requests; `status_view`.
- `progress show` exposes `checkpoint_requested` (advertised mechanism, not an interrupt).
- CLI `momotron supervise run|stop|status`.
- SPEC REQ-MOMO-016 (+ amendment row), matrix row, coverage count 16, docs/architecture.md
  "Supervision".
- tests/test_supervisor.py (9 tests): missing telemetry with a live process, provider delay
  within budget, stall needs liveness, clock backwards/jump, budget exhaustion and blocked
  (escalate only under `act`), two supervisors and dead-owner takeover with fencing, idempotent
  and revision-checked actions, no claims/dispatch/decisions across restarts, stop/resume via CLI.

## Commands (actual exit codes)
- `uv run pytest -q tests/test_supervisor.py tests/test_progress.py`: exit 0, 27 passed
- `uv run pytest -q`: exit 0, 333 passed
- `uv run ruff check .`: exit 0

## Limits
- Never cancels, retries, claims or dispatches; escalation is a ledger record for a human.
- Workers that never emit telemetry are `unknown`, by design.
- Real provider delays and stalls are deferred to the live trial (deferred-live-cases.md).

## Next
bounded-sessions.
