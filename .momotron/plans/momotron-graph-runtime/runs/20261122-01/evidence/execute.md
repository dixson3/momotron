# execute — accepted (real-ACPX smoke pending at final integration)

- Commits: 3bada3f "Drive graph execution through a controller loop with attempt-scoped worker dispatch"; 3c50f3f "Prompt the named ACPX controller session from graph execute".
- Worker: momo-resume-worker (acpx, claude-opus-5-5). Turns:
  - execute (briefs/execute.md): ended end_turn with no report while its full suite was backgrounded; that suite was killed at teardown.
  - execute-fix: corrected README `--generation G` → `1` and wrote the missing report.
  - execute-controller (briefs/execute-controller.md): added at the operator's requirement that the named ACPX controller session make the execution decisions. Report in /tmp/momo-resume/worker-execute-controller.log §1–5.
- Delivered:
  - `momotron_lib/graph_execute.py`: Sessions, AcpxWorker, Controller with lease, heartbeat and restarts, the observer, and accept_reply/settle.
  - Processes `plan-task` and `plan-controller` (the pinned controller role).
  - Verbs `mount`, `execute` (prompts the controller session and returns a receipt; `--wait`), `controller-step`, `dispatch`, `close`, `observe`, `worker-reply`, `sessions`.
  - `pim_backend` reads ADR 0017 run outcomes.
  - Policy: `mount_revision`, exact alias matching.
  - Prompt events recorded in `runs/<id>/sessions/prompts.jsonl`.

## Acceptance → tests (real binding a143f3a; fake acpx)
| Clause | Test | Result |
| :-- | :-- | :-- |
| Run without routine approvals; hooks where sealed; guarded closes | test_runs_to_completion_without_routine_approvals | pass |
| Operator entry prompts the controller session; observe returns while it runs; worker prompted only from controller dispatch; distinct sessions; failed hook refuses only its owner's guarded close | test_execute_prompts_the_controller_session_which_alone_dispatches_the_worker | pass |
| Configured decision gate (in process and through the controller session; stale generation refused; resume in the same session) | test_a_configured_decision_gate_pauses_only_its_branch; test_a_decision_gate_through_the_controller_session | pass |
| Controller restart (after claim, after submit before ack, after a hook tool-step claim): same attempt ids | test_a_controller_restart_resumes_with_the_same_attempts | pass |
| Duplicate worker reply → one accepted result; conflicting reply refused | test_a_duplicate_worker_reply_is_one_accepted_result | pass |
| Exhaustion pauses the owner; retry resumes | test_exhausted_work_pauses_its_owner_and_retry_resumes | pass |
| ADR 0017 baseline failures (3) | test_process_retries_are_bounded; test_process_tampered_checks_cannot_bypass_failing_check_then_exhausts; test_takeover_that_exhausts_the_pim_budget_says_blocked | pass |

## Controller verification
- At 3bada3f, before commit:
  - Focused execute, policy and pim backend tests → 64 passed (193 s).
  - Full suite → 2 failed, 562 passed (540 s): `freeze_to_sqlite` (known, cutover) and the README placeholder, which was then fixed.
  - test_skill + test_installation + test_graph_tools → 27 passed.
- At 3c50f3f, before commit:
  - test_graph_execute, test_graph_policy, test_skill, test_installation, test_graph_layout and the smoke file → 34 passed, 1 skipped (opt-in smoke) (337 s).
  - No new pim-owner processes; ruff check exit 0.
  - `uvx pyright` on every changed or added .py file → 0 errors (24 before, per the worker).
- acpx argv checked against real `acpx` help: global `--model`, `--approve-all`, `--non-interactive-permissions`, `--timeout`, then `claude prompt -s NAME -f FILE`.

## Pending / limitations
- **Real-ACPX smoke** (`MOMOTRON_REAL_ACPX=1 … pytest -s -m real_acpx tests/smoke/real_acpx_execute.py`) runs once at final integration. It must show the controller and worker session ids, the ordered prompt events, attempt ids, the hook run and the guarded close. Execute is reopened if it fails.
- The fake acpx does not exercise a real agent choosing verbs, permissions, a partial or timed-out turn, or an agent bypassing the verbs.
- The heartbeat refreshes only per verb; `finish_prompt()` is not called unless `--wait` is used.
- Runs created before 3c50f3f lack the pinned plan-controller role and need `rerun`.
- A plan `include` with no rule resolves with empty params (docs-sync fails only at hook time). Carried to record and cutover.
- Two orphaned owners from the pim checkout build appeared during the worker's runs (07:27) and exited on their own. Every controller result above used release a143f3a.
- Pyright: the whole-source count in skills/momotron and tests stood at 41 at 3bada3f. The typing item brings it to 0 before push, with the two test files explicitly in scope.
