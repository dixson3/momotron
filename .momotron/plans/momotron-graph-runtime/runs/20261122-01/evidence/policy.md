# policy — accepted

- Commit: 4b71d79 "Resolve guidance into opt-in ADR and documentation completion hooks"
- Worker: momotron-graph-worker (acpx, claude-opus-5-5), brief /tmp/momotron-controller/briefs/policy.md. That session and its relay were stopped before a report was produced. A resumed controller (2026-11-22) reviewed the uncommitted working tree and verified it independently (below).
- Delivered: `momotron_lib/graph_policy.py` (load/snapshot guidance into a `guidance`-app mount, resolve, why, seal, run_hook, close, ready); hook processes `plan-adr-sync`, `plan-docs-sync` (process.edn + agent roles); bundled read-only tool `md-link-check`; `momotron graph policy-resolve|policy-why|policy-seal`; planning revisions after acceptance now start a new validation generation (planning epic guard close/reopen); open_store starts the owner itself with a 512 MiB buffer pool (`MOMOTRON_PIM_BUFFER_POOL_BYTES`); dispatchers share one pim handle per namespace; docs.
- Decisions: `must` always includes (plan exclude = conflict → persisted intervention, sealing refused); `should` includes unless the plan excludes; `may` only on plan include; plan include without a rule has level `plan`. A policy edit is a plan edit → new revision, new resolution, new validation generation; the older resolution's seal is `stale-seal`.

## Acceptance → tests (tests/test_graph_policy.py, real binding a143f3a)
| Clause | Test | Result |
| :-- | :-- | :-- |
| ADR sync on two epics (e1, e2), docs sync on one (e1); why each hook exists (rule, level, source sha256/revision, plan selection) and why omitted | test_selected_hooks_run_distinctly_and_a_failed_hook_blocks_only_its_owner | pass |
| Distinct run per hook, same ADR definition digest, checked evidence (tool outputs, affected paths + digests, evidence file digest, owner ref) | same | pass |
| Failed hook (broken ADR link) refuses only e1's guarded close; only its dependent e3 is not ready; e2 closes; retry (attempt 2) succeeds idempotently, then close passes | same | pass |
| Plan selection overrides should default; must conflict → visible intervention; policy edit → new revision/generation, stale seal rejected | test_plan_selection_overrides_defaults_must_conflicts_and_stale_seals | pass |
| CLI | test_cli_policy_resolve_and_why | pass |

## Controller verification
- Focused: `MOMOTRON_PIM_SITE=$HOME/.local/share/pim/releases/a143f3a980f1/pim-py/site MOMOTRON_PIM_REQUIRE=1 uv run pytest -q -p no:cacheprovider tests/test_graph_policy.py tests/test_graph_tools.py tests/test_graph_planning.py tests/test_graph_layout.py` → exit 0, **39 passed** (138s); no new pim-owner processes.
- Full suite (same env) → exit 1, **4 failed, 553 passed** (255s); only the 4 known baseline failures (freeze_to_sqlite → cutover; three ADR 0017 outcome tests → execute).
- `uv run ruff check .` → exit 0; `ruff format --check` on every changed file → formatted (22 unrelated files were unformatted before this item).

## Evidence limitations
- No worker report exists for this item; the review is the controller's reading of the diff plus the test results above.
- At resume, 8 orphaned `pim-owner serve` processes (PPID 1) were running from the pim **checkout** build (`pim/target/pim-py/site`) on pytest tmp stores of graph tests, i.e. some test run in the stopped sessions used the checkout binding rather than the pinned release. They were terminated. All results recorded here were produced against release a143f3a only; common.md now forbids the checkout site.
- Editor caches (.clj-kondo/.lsp) in the new process directories were excluded and are now gitignored.
- Carry-overs to execute: `plan-not-mounted` for a revised plan (execution must mount the validated revision); `select.alias` as a string matches by substring; a crashed tool occurrence left `running` is not re-driven.
