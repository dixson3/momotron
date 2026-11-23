# Checkpoint: review-policy (product:review-policy#1)

## Changes (review-policy.patch; pre-edit copies in pre-flat/)
- planning-review red-team role: concerns carry class BLOCKING/NONBLOCKING/DEFERRED, consequence and
  minimum fix; route `revise` only for BLOCKING; appended "Proportionate findings" section
  (proportionality questions, non-blocking categories, one fresh review after simplification then
  operator, never waive a real safety failure).
- Generic reviewer role: same classification and section.
- SKILL.md (Review and Approve), SPEC.md REQ-MOMO-014.g1 plus amendment row, docs/architecture.md
  "Proportionate review".
- tests/test_review_policy.py (5 tests).
No new gate or review subsystem.

## Commands (actual exit codes)
- `uv run pytest -q tests/test_review_policy.py tests/test_skill.py tests/test_processes.py`: exit 0, 31 passed
- `uv run pytest -q`: exit 0, 306 passed (full-suite.log)
- `uv run ruff check .`: exit 0 (ruff.log)

## Limitations
- Bundles frozen before this change keep their own copies of the red-team role; the policy applies
  to newly frozen review processes.

## Next
progress-events.
