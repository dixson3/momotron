---
type: Review
okf_spec: MOMOTRON-PLAN
description: Revision request from review-3 (verdict revise) of supervised-execution-repair-1, listing the definition changes needed for red-team concerns RT3-1 to RT3-4.
---

# Revision request: review-3

Source: [red-team-review-3-1.md](red-team-review-3-1.md) (route `revise`; 1 high, 3 low).
Conformance: 0 concerns. Recorded by the drafting/execution session. The candidate under review
(digest `c077bf9d…`) was not edited during this review run.

| Concern | Severity | Definition change required | Proposed change |
| --- | --- | --- | --- |
| RT3-1 | high | Yes | `check-repair.py repair`: read only lines that start with a 64-hex sha256 followed by whitespace and a path, from both `tree-identity.txt` and `tree-baseline.txt`, so the uv/Python/commit metadata lines are ignored. Add a frozen self-test (`plan-assets/check-repair-selftest.py`), based on the reviewer's `make_fixtures.py`, that builds the correct-shape fixtures from the predecessor's real `tree-identity.txt` and probe logs and requires the positive repair and acceptance cases to pass and the negative cases to fail. `safety-repair` runs it as a check. |
| RT3-2 | low | Yes (contract text) | Confirmed: `planning.py`, `tests/test_planning_inputs.py`, `tests/test_acpx_sessions.py` (and `tests/test_adapters.py`, which is not in `tree-identity.txt`) were rewritten at 2026-11-14 21:24:56, after the predecessor review ended and after the execution session's before/after source snapshot showed no change. All four are now `ruff format` clean, whereas `planning.py` was recorded as not format-clean before, which points to a formatter run. AST equivalence to the reviewed bytes cannot be proven (no copy of those bytes survives). The contract records this drift: `safety-repair` lists it in `tree-baseline.txt`, and the fresh `safety-acceptance` reviews the current tree for sections 1–3 and records drift in `coverage`. |
| RT3-3 | low | Yes (contract text) | State that wrapping post-fix calls in a probe's existing `try_` reporting helper, so that a refusal prints `<label>: refused <code>` instead of raising, is an allowed harness change. The scenario order and the asserted output lines stay the same. |
| RT3-4 | low | Yes | Criterion C2: `verified_by: [safety-acceptance, final-acceptance]`. The `planning-inputs` work is predecessor provenance; `final-acceptance` already verifies every criterion. |

No other part of the plan changes.
