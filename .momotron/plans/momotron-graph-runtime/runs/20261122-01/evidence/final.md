# Final integration — momotron-graph-runtime

Controller: resumed session (2026-11-22), worker session `momo-resume-worker` (acpx, claude-opus-5-5).
pim: installed release a143f3a (binding site ~/.local/share/pim/releases/a143f3a980f1/pim-py/site).

## Items
| Item | Commit(s) | Evidence |
| :-- | :-- | :-- |
| layout, tools, planning | 9aeeb0d…d17568f (earlier session) | layout.md, tools.md, planning.md |
| policy | 4b71d79 | policy.md |
| execute | 3bada3f, 3c50f3f | execute.md |
| record | 6251abb | record.md |
| cutover | c018baa | cutover.md |
| typing (operator gate) | e44a615 | this file |
| checkout config migration | 99ce1b6 | final/checkout-status.txt |
| exported schema regeneration | 3f946cb | this file |

## Baseline failures recovered
The 4 failures at the session baseline (evidence/baseline.md) now pass:
- test_process_retries_are_bounded, test_process_tampered_checks_cannot_bypass_failing_check_then_exhausts,
  test_takeover_that_exhausts_the_pim_budget_says_blocked — ADR 0017 outcomes read in pim_backend (execute).
- test_resume_after_freeze_to_sqlite — pim freezes to a store directory; resolved in cutover.

## Final checks
- **Whole suite** (`MOMOTRON_PIM_SITE=… MOMOTRON_PIM_REQUIRE=1 uv run pytest -q -p no:cacheprovider`):
  - at e44a615: 578 passed, 1 failed (test_schema config.schema.json missing `engine`), 828 s. Fixed in 3f946cb.
  - at 3f946cb: **579 passed, 0 failed, exit 0** (973 s), detached run, log /tmp/momo-resume/final-suite.log.
- **Real-ACPX smoke** (`MOMOTRON_REAL_ACPX=1 … pytest -s -m real_acpx tests/smoke/real_acpx_execute.py`): 1 passed in 133 s. Full output in final/real-acpx-smoke.txt.
  - The operator entry `graph execute --wait` launched the named controller session.
  - The controller agent called only `controller-step`, `dispatch` and `close`; its transcript has 0 direct pim calls.
  - The worker session was prompted 3 times, each with `parent=dispatch:<attempt>`.
  - e1's adr-sync hook was satisfied (run 9d000474…), and e1 was closed through its guard (1 seal).
  - Sessions: controller `momo-smoke-20261122-01-controller-90d81276c7e1cce7` (acpx record 5d33760d-6ab6-4dba-bbc4-a799f8a5f388, ACP 59c7292e-499e-46a8-8245-460f96dd004f); worker `momo-smoke-20261122-01-worker-745481ac5efecc8c` (record b6e9b751-3319-43c7-9836-2ce629601cac, ACP be30583a-4c4b-4e03-86b4-87551f119790).
- **Pyright**: `uvx pyright` across the whole tree → 0 errors (1 pre-existing warning). Momotron/ and .momotron/ historical evidence is excluded and was not edited. Ruff check: 0.
- **Installed copy**:
  - `uv tool install --from . momotron` into temporary UV_TOOL_DIR/UV_TOOL_BIN_DIR.
  - In a fresh project with spaces in its path: `init` writes `engine: graph`; `new` creates `.momotron/plans/demo/plan.edn`; no Momotron/ directory is created; the graph verbs are present.
  - All 26 bundled graph and tool files are byte-identical to the repo.
- **Legacy compatibility**:
  - The checkout now has `engine: graph` with plans_root kept. The four Momotron/ bundles (including supervised-execution, which has an active run) still resolve to YAML in place, and Momotron/ is unmodified.
  - A scratch-copy `new` lands under .momotron/plans/.
  - Cutover tests cover interrupted-bundle resume in place.

## Limitations carried forward
- Real-ACPX smoke: acpx reported no agent session ids (`agent=None`); the heartbeat refreshes per verb only; nothing stops a misbehaving agent from bypassing the verbs. The observer-reliability plan covers stronger supervision.
- Credentials inside pim journal values are not redacted from graph.edn (files are).
- `render` for graph plans is minimal; `convert` drops `:process` invocations (reported in its loss report).
- Exported JSON schemas have no generator; the drift was caught by test_schema.
- Process notes:
  - The execute worker turn ended with no report.
  - The cutover worker ran `git stash`/`pop` once (checked: nothing lost).
  - Leftover owners from the pim checkout build were observed early; every accepted result used release a143f3a.
