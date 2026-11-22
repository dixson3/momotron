# repeat — accepted

- Commit: pim dcbca14 "Add bounded review rounds as child invocations"
- Contract: ADR 0018. `run repeat PROCESS --owner --hook --subject REV [--max-rounds N] [--independent]`, `run rounds OWNER --hook H`; Python `Pim.repeat`, `Pim.rounds`. Round iteration is part of the invocation key; bound, subject and independence pinned in the binding; `round_decision` (continue/accept/exhaust) recorded on each round run.
- Acceptance tests (crates/pim-app/tests/repeat.rs, crates/pim-cli/tests/repeat_cli.rs, crates/pim-py/tests/test_repeat.py, docs/tutorial/review-rounds.edn):
  - Review, revise, independent re-review: `review_revise_and_independent_second_review_accepts_the_latest_subject`
  - Only latest subject passes: `only_the_latest_subject_revision_can_pass`
  - Always-revise reaches exception end at bound across restarts: `always_revise_reaches_the_exception_end_at_the_bound_across_restarts` (journal rebuild each step); `always_revise_exhausts_at_the_bound_across_processes_and_restarts` (separate pim processes, owner stopped between steps)
  - Acyclic preserved: `a_cyclic_review_loop_is_still_refused`
- Also fixes invoke: recursion identity is mount digest + local process key (one mount may hold several processes); occurrence-owned runs without caller default plan to the mount name. ADR 0016 updated.
- Controller gates (independent, v4): fmt OK; clippy OK; cargo test 107 suites / 826 passed / 0 failed; pytest 40 passed; tutorials passed
- Gaps: series advances only when caller calls `run repeat`; subject revisions are caller-reported (not verified against artifacts); independence excludes only the reviser.
