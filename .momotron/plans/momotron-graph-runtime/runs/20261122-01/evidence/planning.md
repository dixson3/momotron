# planning — accepted

- Commit: 4d80fb8 "Run plan validation, research and experiments from the foreground session"
- Worker: momotron-graph-worker (acpx, claude-opus-5-5), brief /tmp/momotron-controller/briefs/planning.md; turn ended `end_turn` with a report.
- Delivered: `momotron_lib/graph_planning.py`; `skills/momotron/graph/planning.edn`; processes `plan-validation`, `plan-research`, `plan-experiment` (process.edn + agent roles); bundled tools `findings-check`, `text-metrics`; `momotron graph plan-next|plan-submit|plan-revise|plan-status|interventions|answer|research|experiment|provenance`; docs.
- Design notes: validation uses pim repeat rounds (`repeat`/`rounds`, continue/accept/exhaust); exhaustion ends the validation run `exception` and persists an intervention before `blocked-human`; `answer extend` = `invoke --retry` with a fresh round budget. One pim handle per namespace (see pim finding below).

## Acceptance → tests (tests/test_graph_planning.py)
| Clause | Test | Result |
| :-- | :-- | :-- |
| Contradictory criteria, revise, rerun both reviews, show dispositions | test_contradictory_criteria_are_revised_and_both_reviews_rerun (rounds (1,r1,revise),(2,r2,accept); both reviewers saw r2; dispositions `fixed` resolved_in r2); test_a_review_bound_to_an_older_revision_is_rejected; test_a_finding_without_subject_or_disposition_cannot_route_accept | pass |
| Exhausted review budget yields a visible intervention | test_an_exhausted_review_budget_yields_a_visible_intervention (visible from a new process; stale generation rejected) | pass |
| Research and experiments attach evidence to the plan revision | test_research_and_experiments_attach_evidence_to_the_plan_revision (negative experiment accepted; tampering detected) | pass |
| Foreground loop through CLI | test_cli_foreground_loop_runs_a_round_through_subprocesses | pass |

## Controller verification
- Full suite `MOMOTRON_PIM_SITE=… MOMOTRON_PIM_REQUIRE=1 uv run pytest -q -p no:cacheprovider` → exit 1, **4 failed, 550 passed** (223s); the 4 known failures only.
- `uv run ruff check .` → exit 0.

## pim finding (recorded, not patched; Momotron works around it)
Many concurrently open `pim.Pim` handles on one Ladybug store exhaust the owner's buffer pool; the write is committed to the journal but not applied natively.
- Repro (copied here as `pim-handle-buffer-pool/`): `cd <tmpdir with planning.edn val.edn res.edn> && PYTHONPATH=$HOME/.local/share/pim/releases/a143f3a980f1/pim-py/site uv run --no-project --with pydantic python pim-handles-repro.py node`
  - 16 handles → `invoke validation ERR command bc79e997-… committed at sequence 18; native application pending: LadybugDB: Query execution failed: Buffer manager exception: Unable to allocate memory! The buffer pool is full and no memory could be freed!`
  - Control, same script with the 12 extra handles removed (4 handles) → `invoke validation ok created`.
- Reproduced independently by the controller against release a143f3a. Workaround in Momotron: share one handle per namespace and pass the actor via `by=`. Follow-up for pim: report upstream (pim repository not modified per instructions).
- Open follow-ups: a revision after an accepted series is not re-validated (pim `--retry` only after failure) — policy/execute generation handling; a tool occurrence left `running` after a crash is not re-driven by the planner loop.
