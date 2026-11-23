# Checkpoint: progress-events (product:progress-events#1)

## Changes
- New `momotron_lib/progress.py`: `emit`, `view`, `record_verified_checks`, `write_projection`.
  Ledger-backed (`state["progress"][attempt]`), one transaction per event; per-attempt sequence
  with idempotent duplicates (same content or event ID), `progress-stale`, `progress-gap`;
  running-attempt and definition-digest identity checks; allowlisted, typed, size-limited,
  redacted data; liveness / asserted / verified clocks kept separate; heartbeats counted only;
  inline retention 200 with blob archives as audit links; non-authoritative progress.json.
- runner.submit records runner-run acceptance checks as verified evidence.
- CLI `momotron progress emit|show` (verbs_run.py); schema export
  `schemas/progress-event.schema.json`.
- SPEC REQ-MOMO-015 (+ amendment row), requirements matrix row, coverage test now expects 15
  requirements, docs/architecture.md "Progress (REQ-MOMO-015)".
- tests/test_progress.py (18 tests): ordering/duplicates/stale/gap, forged check pass, verified
  clock (artifact and runner checks), noisy heartbeats, late events after submit/interrupt,
  malformed payloads, redaction, wrong identity, concurrent writers, retention archives, digest
  and completion invariance, CLI and projection.

## Commands (actual exit codes)
- `uv run pytest -q tests/test_progress.py tests/test_schema.py`: exit 0, 41 passed
- `uv run pytest -q tests/test_coverage.py tests/test_skill.py tests/test_runner.py tests/test_adapters.py`: exit 0, 49 passed
- `uv run ruff check .`: exit 0
- `uv run pytest -q`: exit 0, 324 passed (full-suite.log); rechecked progress/cli/adapters after a pi-lens reformat of verbs_run.py

## Limitations
- Progress is not yet consumed by a supervisor (next task) or shown in `status` (integration).
- Redaction is pattern-based; the allowlist and size limit are the main defense.

## Next
supervisor.
