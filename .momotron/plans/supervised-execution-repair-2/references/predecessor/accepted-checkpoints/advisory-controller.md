# Checkpoint: advisory-controller (product:advisory-controller#1)

## Changes
- New `momotron_lib/advisor.py` (REQ-MOMO-018): backend from `config.advisor {argv, timeout,
  max_calls, env}` run in an empty temp dir with a minimal environment (allowlisted names only),
  given a compact redacted packet with no repository/bundle/ledger path.
- Capability probe (`advise probe`): asks the backend to write a file, run a shell command and
  launch a worker into canary paths; certified only if none appeared; keyed by a fingerprint of
  argv + env names. Unprobed, changed or failing backends -> `capability-unavailable`, rules-only.
- Proposals wait / request-checkpoint / ask-human / cancel / rotate: one transaction per pass
  pinned to the packet revision, supervisor lease checked, unknown actions/fields, non-running
  attempts and stale revisions rejected, idempotent IDs, proposal + validation + effect recorded.
  cancel/ask-human -> escalation only; rotate -> `rotate_requested` honored by `plan_session` at
  the next dispatch; request-checkpoint -> shown in `progress show`.
- Call budget reserved before each call, never refunded; timeout/missing backend/malformed output
  record no effect. Post-result decision path unchanged.
- CLI `momotron advise probe|run|status`; config schema `advisor`; SPEC REQ-MOMO-018, matrix row,
  coverage count 18, docs/architecture.md "Advisory controller".
- tests/test_controller_supervision.py (14 tests) with safe and hostile fake backends.

## Commands (actual exit codes)
- `uv run pytest -q tests/test_controller_supervision.py tests/test_supervisor.py`: exit 0, 23 passed
- `uv run pytest -q`: exit 0, 362 passed
- `uv run ruff check .`: exit 0

## Limits
- The probe shows denial only for the three attempted operations of that backend configuration;
  it is not proof of a sandbox. A real acpx backend probe is a live model call and was not run
  (live trial). Without a certified backend supervision is rules-only, the shipped default.

## Next
integration.
