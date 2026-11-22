# closeguard — accepted

- Commit: pim 7b0ddfa "Enforce completion guards on issue close"
- Contract: ADR 0019. Per-node opt-in `completion_guard`; `pim node guard enable|seal [--hook H ...|--none]|show`; Python `guard_enable/guard_seal/guard_show`; Node `guardEnable/guardSeal/guardShow`. Enforcement in `closeguard::check_batch` inside `process::guarded_apply` (LadybugDB writer lock). Refusal code `close_guarded` (envelope `conflict`), no writes.
- Hook satisfied only by: recorded `succeeded` outcome (legacy recorded:false excluded) + outputs present + binding generation == owner `hook_generation`; repeat hooks need an `accept` decision.
- Acceptance tests (crates/pim-app/tests/closeguard.rs, crates/pim-cli/tests/closeguard_cli.rs, crates/pim-node/tests/closeguard_verbs.rs, crates/pim-py/tests/test_closeguard.py):
  - Guarded issue starts work: `a_guarded_issue_can_start_work`
  - Direct/generic close vs pending/stale/failed: `pending_failed_and_satisfied_hooks_across_every_close_route`, `a_legacy_success_without_a_recorded_outcome_does_not_satisfy`, `a_repeat_hook_needs_an_accepted_round`, `required_children_must_be_closed`, `doc_close_and_doc_set_are_guarded_on_instances`
  - Concurrent close: `concurrent_closes_and_a_close_racing_the_hook_never_pass_a_pending_hook` (separate processes)
  - Reopen invalidates success: `an_authorized_reopen_invalidates_obsolete_success`
  - Imported data: `guard_state_and_satisfaction_survive_export_and_import`
- Controller gates (independent, v5): fmt OK; clippy OK; cargo test 110 suites / 839 passed / 0 failed; pytest 41 passed; tutorials passed
- Controller legacy probe (evidence/legacy-probe.sh): store and completed run written by installed pre-change pim (release e26aad707e78); new build reads legacy run as succeeded/recorded:false, closes unguarded issue, refuses guarded epic via close and node update --status closed (`close_guarded: hook review is missing for generation 1`). Passed.
- Gaps: commands under `pim node guard` (not top-level `guard`) to keep stored apps' verbs safe; raw writes and tombstones outside guarantees; any validated reopen counts as authorized; race test checks invariant on either ordering.
