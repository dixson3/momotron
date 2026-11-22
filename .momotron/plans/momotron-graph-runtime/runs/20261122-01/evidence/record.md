# record — accepted

- Commit: 6251abb "Publish replayable run archives with offline verification and restore"
- Worker: momo-resume-worker (acpx, claude-opus-5-5), brief /tmp/momotron-controller/briefs/record.md. The turn ended end_turn at 09:02 with a full report (/tmp/momo-resume/worker-record.log §1–5).
- Delivered:
  - `momotron_lib/graph_record.py`: publish, inspect, verify, restore and trace.
  - Verbs `publish|inspect|verify|restore`.
  - Policy `hook-params-missing`.
  - Docs ("Record" section).
- Decisions:
  - Publish holds the controller lease and settles pending results before it starts.
  - Redaction records path, kind, count and original sha256, never the value.
  - export/import go through the pim CLI, accepted only when its capabilities sha256 equals the binding's manifest (`pim-cli-mismatch` otherwise).
  - `archive.json` records the head; a resumed publish must reach the same head (`head-moved`).
  - restore uses `graph import --fork` (ADR 0020).

## Acceptance → tests (real binding a143f3a)
| Clause | Test | Result |
| :-- | :-- | :-- |
| Finish and publish (result.edn last; interrupted publish resumes at the same head) | test_graph_record.py::test_a_published_run_moves_verifies_traces_and_restores | pass |
| Move to a fresh checkout (path with spaces); verify digests offline with no owner started | same | pass |
| Trace each epic close → seal → hook run → accepted attempt → checked artifact (distinct per epic); restore via fork | same | pass |
| Detect a missing or altered artifact (names it) | same | pass |
| Credential redaction | same | pass |
| Unfinished run, live controller, moved head refused; terminal exception | test_publish_refuses_unfinished_runs_live_controllers_and_a_moved_head | pass |
| Plan include without a rule refused | test_graph_policy.py::test_a_plan_include_without_a_rule_needs_params | pass |

## Controller verification
- test_graph_record + test_graph_policy + test_skill → exit 0, 13 passed (93 s); no new pim-owner processes.
- ruff check exit 0; `uvx pyright` on all changed or added .py files → 0 errors.
- The worker also ran the remaining test files in foreground chunks (reported): 517 passed, 1 failed (test_resume_after_freeze_to_sqlite, known, cutover). The controller's single whole-suite run is at final integration.

## Limitations
- Credentials inside pim journal values (worker outputs) remain in graph.edn; only files are redacted (documented).
- The copy test leaves out store/; restore covers the fork path only.
- Workspace artifacts that changed after they were checked are noted and not copied.
- tests/test_graph_record.py has a ruff F811 per-file ignore for fixtures imported from test_graph_execute.py.
