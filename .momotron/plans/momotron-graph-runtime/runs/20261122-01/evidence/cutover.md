# cutover — accepted

- Commit: c018baa "Default fresh plans to the graph runtime and keep legacy YAML bundles in place"
- Worker: momo-resume-worker, brief /tmp/momotron-controller/briefs/cutover.md. The turn ended end_turn at 09:31 with a report (/tmp/momo-resume/worker-cutover.log §1–5).
- **Rule violation reported by the worker:** it ran `git stash` and `git stash pop` once to measure a pyright baseline. The controller checked: the stash list is empty, and the dangling stash commit e00844f differs from the working tree only in two later worker edits (verbs_bundle.py, verbs_plan.py). Nothing was lost; no foreground files were affected.
- Decisions:
  - `engine.py` chooses the engine: graph for fresh plans; yaml for configs that pin plans_root, `engine: yaml`, or an existing YAML bundle. A named plan resolves from its files on disk.
  - The normal verbs handle graph plans; `convert` writes plan.edn and conversion.json and leaves the bundle unchanged.
  - `momotron pim` verbs are kept as the legacy backend, with migration notes.
  - `freeze_to_sqlite` is resolved, not retired: pim a143f3a freezes to a store directory.
  - Gate marker `graph_default_gate`.
  - Shared fixtures moved to conftest; the F811 ignore is removed.

## Acceptance → tests (real binding a143f3a)
| Clause | Test | Result |
| :-- | :-- | :-- |
| Fresh plan uses EDN and the new root (path with spaces) | test_graph_e2e.py::test_fresh_plans_use_the_graph_runtime_end_to_end; test_config.py::test_init_creates_support_tree_and_ignored_cache | pass |
| Interrupted legacy bundle resumes in place with the YAML engine | test_graph_e2e.py::test_a_legacy_yaml_bundle_resumes_in_place_with_its_own_engine; test_config.py::test_init_with_the_yaml_engine_keeps_the_legacy_layout | pass |
| Integration through the normal entry points with the actual binding, covering:<br>- two epic hooks<br>- a failed review round<br>- controller restart and replay<br>- gate<br>- failed hook and retry<br>- stale reply refused<br>- publish and fork restore trace | test_fresh_plans_use_the_graph_runtime_end_to_end | pass |
| Explicit conversion with a loss report | test_convert_a_yaml_bundle_with_a_loss_report_keeping_the_original | pass |
| Pre-3c50f3f runs report a rerun hint | test_runs_without_the_pinned_controller_role_report_the_rerun_hint | pass |
| Last baseline failure | test_pim_backend.py::test_resume_after_freeze_to_sqlite | pass |

## Controller verification
- An earlier controller run was invalid: zsh did not split `env $E`, so MOMOTRON_PIM_REQUIRE was unset and 16 tests skipped. It was rerun with explicit exports:
  - test_graph_e2e + test_pim_backend + test_config + test_skill → 43 passed (121 s);
  - test_e2e + test_bundles + test_planning_inputs + test_graph_record + test_installation → 33 passed (80 s).
- No new pim-owner processes; ruff check exit 0.
- Pyright on changed files: 4 errors, all pre-existing (pim_backend.py:223/225/226, conftest.py:148). The typing item owns them.

## Limitations (worker §5)
- `render` for graph plans is a minimal table.
- `run` on a graph plan always waits.
- `plan start` ignores the YAML-only options.
- `convert` drops `:process` invocations (reported) and reports approval gates as unsupported.
