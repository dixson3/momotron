# layout — accepted

- Commit: 9546152 "Add portable graph plan directories with pinned runs and capability gate"
- Worker: momotron-graph-worker (acpx, claude-opus-5-5), brief /tmp/momotron-controller/briefs/layout.md.
- Delivered: `momotron_lib/graph_layout.py`, `verbs_graph.py` (`momotron graph binding|list|new|validate|start|resume|rerun|show`), example `skills/momotron/examples/graph-plan/plan.edn`, `docs/graph-runtime.md`, `tests/test_graph_layout.py`; `binding_info()` reports contract, manifest sha256, source revision; test fix for the installed-release site layout.
- Layout: `.momotron/plans/<plan>/{plan.edn, revisions/<semantic_sha256>.edn, runs/<YYYYMMDD-NN>/{run.json, inputs/{plan.edn,manifest.json,guidance/,processes}, store/, attempts/, artifacts/}}`; store DSN `ladybug:runs/<id>/store`; plan mounted as `plan` via `graph_mount` with `file:` DSN relative to the plan directory.
- Capability gate: contract pim-plan-contract v1 + graph_mount@1, invoke@2, run_outcomes@1, attempt_identity@1, guarded_close@2, repeat_rounds@1, export_restore@1, offline_inspection@1; error `pim-capabilities-unsupported` before anything is created (also on validate/resume/rerun).

## Acceptance → tests (tests/test_graph_layout.py)
| Clause | Tests | Result |
| :-- | :-- | :-- |
| Create and reopen a plan in a path containing spaces | test_create_and_reopen_a_plan_in_a_path_containing_spaces; test_rerun_of_an_edited_plan_pins_the_new_revision_and_references_the_source; test_relative_file_dsns_resolve_against_the_plan_directory | pass |
| Definition validates and instantiates | test_definition_validates_and_instantiates_into_the_run_store; test_an_invalid_plan_is_rejected_with_diagnostics_and_creates_no_run | pass |
| Unsupported capabilities reported before any run starts | test_unsupported_capabilities_are_reported_before_any_run_starts[missing,downgraded,other-contract]; test_resume_is_gated_before_the_store_is_opened; test_the_runtime_requirements_match_the_installed_release | pass |

## Controller verification
- `MOMOTRON_PIM_SITE=$HOME/.local/share/pim/releases/a143f3a980f1/pim-py/site MOMOTRON_PIM_REQUIRE=1 uv run pytest -q -p no:cacheprovider` → exit 1, **4 failed, 527 passed** (221s); failures are the 4 known (test_resume_after_freeze_to_sqlite, test_takeover_that_exhausts_the_pim_budget_says_blocked, test_process_retries_are_bounded, test_process_tampered_checks_cannot_bypass_failing_check_then_exhausts). Baseline 5th failure fixed.
- `uv run ruff check .` → exit 0.
- Manual CLI in a fresh git project at `…/ctl probe dir` (spaces), MOMOTRON_PIM_* unset (binding via user config `pim.site`): `momotron graph --project "$D" new|validate|start|resume|rerun|list|show demo` → all exit 0; start run 20261122-01 store_uuid 71f2b7c7…; resume same run and same store_uuid; rerun → 20261122-02 store_uuid 0f0d7735… with source plan_digest 893e2da2…; `pgrep -fl pim-owner` → 0 afterwards.
- Gaps (accepted, tracked to later items): guidance snapshot not yet in graph (policy); no plan-level lock for concurrent `start`; store relocation/reconcile (record).
