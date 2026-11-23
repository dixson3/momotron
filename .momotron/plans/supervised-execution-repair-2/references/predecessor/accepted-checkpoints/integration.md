# Checkpoint: integration (product:integration#1)

## Changes
- New `momotron_lib/trial.py` (REQ-MOMO-019, no model calls): `activate` copies the approved
  `evaluation/authorize-live` gate evidence into `state.trial_authorizations[id]` once
  (activated_at, fixed deadline; limits validated against 24 / 2700 / 600, lower wins);
  `reserve` takes durable, never-refunded prompt reservations under the ledger lock; attempt
  `active`/`suspended` segments; operator-only child decisions (request suspends the parent;
  `decide` needs a human, matching digest, unexpired request; idempotent/conflict rules);
  `prepare_fixture` from immutable inputs; `write_manifest` (FAIL on breach, INCONCLUSIVE
  otherwise unless full PASS); `status_view`.
- `momotron status` gains `supervision` (clock source and age, health, session identity, usage
  availability, lease, trials). Receipts record acpx-reported usage (`native.usage_tokens`).
- CLI `momotron trial activate|status|reserve|request|decide`; `successor --repair` with a
  bounded repair count (2; more needs `--rescope-actor/--rescope-evidence`).
- Fixed: successor-of-successor crashed on copied `references/predecessor`; older history is now
  nested under `references/predecessor/predecessor/`. Fixed: `progress.view(limit=0)` returned
  every event.
- SPEC REQ-MOMO-019 (+ amendment row), matrix row, coverage count 19, docs/architecture.md
  "Trial harness and status", README "Progress, supervision and live trials", SKILL.md
  "Progress and supervision (optional)".
- tests/test_trial_harness.py (15): frozen supervised-live graph reject path (zero live claims)
  and approve path, worker cannot authorize, durable authorization across restart, ceilings,
  lower limits with 8 concurrent reservers (exactly 3 succeed), deadline / attempt time / cost
  telemetry, child decision pause/resume with non-human, stale, duplicate, conflicting and
  timed-out replies, fixture recreation, the plan's frozen /2 checker on an INCONCLUSIVE
  manifest (accepted), a truthful overrun FAIL (accepted), a relabelled overrun, missing
  authorization, wrong prompt count and malformed JSON (all rejected).
- tests/test_supervision_cli.py (6): status evidence/session/usage, CLI verbs, failed acceptance
  -> `successor --repair` -> fresh acceptance with predecessor history kept, bounded repair
  count and human re-scope, view limit, new modules shipped.

## Commands (actual exit codes)
- `uv run pytest -q`: exit 0, 383 passed (full-suite.log)
- `uv run ruff check .`: exit 0 (ruff.log)

## Not done / limits
- No live trial, live acpx call or live advisor probe (awaits `evaluation/authorize-live`).
- Real arm runs (smoke, three policies x two fixtures) are the evaluator's job after
  authorization; deferred cases are in plan-assets/deferred-live-cases.md.
- The evaluator role is frozen and does not mention deferred-live-cases.md (review-6 RT6-2,
  nonblocking); the plan's evaluation description does.

## Next
final-acceptance (fresh independent reviewer).
