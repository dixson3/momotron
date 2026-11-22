# outcome — accepted

- Commit: pim e269280 "Give process runs explicit terminal outcomes"
- Contract: ADR 0017. Outcomes created/running/retrying (nonterminal); succeeded/exception/cancelled/exhausted (terminal). `run cancel`. Profile: end `:result :success|:exception`, error end, `:outputs` contract. Rust `invoke::satisfies_success`; Python `Pim.run_outcome`, `Pim.satisfies_success`, `Pim.cancel_run`.
- Acceptance tests (crates/pim-app/tests/outcome.rs, crates/pim-cli/tests/outcome_cli.rs, crates/pim-py/tests/test_outcome.py):
  - Success needs selected end + contract: `success_needs_the_success_end_and_the_contract_and_records_references`, `a_success_end_without_its_contract_is_an_exception`, `completion_type_checks_declared_outputs_without_writing`
  - Exception/cancelled/exhausted never satisfy success: `an_exception_end_is_not_success`, `exhaustion_ends_the_run_at_the_error_end_or_as_exhausted`, `cancel_records_reason_and_actor_and_is_final`
  - Legacy runs load: `a_completed_run_without_a_recorded_outcome_still_loads`
- Controller gates (independent, v3): fmt OK; clippy OK; cargo test 105 suites / 820 passed / 0 failed; pytest 39 passed; tutorials passed
- Controller decisions: closeguard must require `recorded: true` success (legacy completed runs read succeeded/recorded:false and must not satisfy a guard). `run --help` header fix deferred to parity (new process app revision; keep historical compat hash).
- Gaps: output types checked at top level only; no doc-mode cancel.
