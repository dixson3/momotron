---
type: Evidence
okf_spec: MOMOTRON-DOC
description: Certification of first-class configurable planning (REQ-MOMO-014) — commands, versions, counts, acceptance mapping and unverified behaviour.
---
# Configurable planning validation

Recorded 2026-11-14 in `/Users/james/workspace/dixson3/momotron` while implementing
[`docs/plans/configurable-planning/plan.md`](../plans/configurable-planning/plan.md). Every
count below is from a run whose output was read. The earlier bootstrap certification is
[bootstrap.md](bootstrap.md).

## Environment

| Tool | Version |
| :-- | :-- |
| Python (pinned) / supported floor | Python 3.13.11 / Python 3.12 (uv-managed, `--isolated`) |
| uv | 0.13.7 |
| Node.js / npm / Vercel `skills` CLI | v24.20.0 / 12.2.2 / 1.8.1 |
| Browser for UI tests | Playwright 1.65.2 (Chrome channel fallback as in bootstrap) |

## Baseline before any edit

`uv run pytest`: 207 passed, **3 errors**, all in `tests/test_installation.py`: under npm 12
`npx -y skills@1.8.1 …` fails with `sh: skills@1.8.1: command not found`. `uv run ruff check .`
passed. Fix: the test now invokes `npx -y --package=skills@1.8.1 skills …` (npm 12 no longer
treats a versioned package spec as the binary name).

## Commands and results (final)

| Command | Result |
| :-- | :-- |
| `uv run pytest -q` (Python 3.13) | **236 passed**, 0 skipped |
| `uv run --python 3.12 --isolated --with pytest --with pyyaml --with playwright==1.65.2 --with ruff pytest -q -rs` | **236 passed**, 0 skipped |
| `uv run ruff check .` | All checks passed |
| `uvx yamllint -c .yamllint.yaml skills/momotron/processes skills/momotron/examples` | no findings |
| `npx -y --package=skills@1.8.1 skills add <checkout> --skill momotron -y --agent claude-code --copy` | exit 0; 91 files installed; installed copy runs `plan start` and `run` to `planning/scope/capture` from `catalog:planning` without the checkout |
| `uvx --no-cache --from <checkout> momotron plan start …` / `next` | wheel-installed package starts planning; the packet's role prompt comes from the packaged catalog |

Test counts by module: `test_planning.py` 24 (new), `test_e2e.py` 2 (one new),
`test_installation.py` 4, `test_handoff.py` 3 (one new), `test_runner.py` 22, `test_coverage.py` 4, `test_skill.py` 6,
`test_render.py` 17, `test_schema.py` 23, others unchanged from bootstrap.

## Acceptance criteria → evidence

| Area | Tests (`tests/test_planning.py` unless noted) |
| :-- | :-- |
| Bootstrap | `test_objective_only_start_reaches_a_planning_node_without_product_approval`, `test_planning_start_requires_a_human_and_happens_once` |
| Configurability | `test_project_component_override_changes_execution_order`, `test_wrapper_with_distinct_id_composes_and_freezes`, `test_wrapper_reusing_its_base_id_is_rejected`, `test_planning_only_operations_are_rejected_outside_planning` |
| Isolation | `test_workflow_digest_is_stable_through_revisions_and_config_changes` |
| Publication | `test_invalid_candidate_is_never_published`, `test_stale_and_drifted_candidates_cannot_replace_the_current_one`, `test_interrupted_publication_recovers_conservatively` (roll-forward and conflict) |
| Review | `test_review_binds_the_candidate_and_stale_reviews_cannot_approve`, `test_revision_round_gets_a_fresh_review_and_review_history` |
| Authority | `test_scope_approval_planning_completion_and_agents_never_authorize_product`, `test_planning_without_review_ends_candidate_ready_and_authorizes_nothing`, `test_only_the_designated_review_gate_grants_approval` |
| Bounds | `test_revision_budget_survives_restart_and_needs_a_human_to_extend`; rejection vs revision in `test_revision_round_gets_a_fresh_review_and_review_history` |
| Human input | `test_questions_survive_restart_reach_dependents_and_need_a_human` |
| Research | `test_research_subprocess_informs_the_draft_before_approval` |
| Product safety | `test_planning_approval_then_product_locks_and_planning_is_closed`, `test_review_process_reference_is_unchanged_for_manual_flow`, existing `test_runner.py` immutability tests |
| Durability | `test_relocated_planning_bundle_resumes_with_identities_intact`, `test_schema1_ledger_upgrades_without_reinterpreting_approvals`, interrupted publication test |
| Distribution | `tests/test_installation.py` (installed tree lists planning assets and examples; installed copy and uvx wheel start planning) |
| End to end | `tests/test_e2e.py::test_planning_lifecycle_through_the_cli`: 42 separate CLI processes; rounds `revision-requested` → `approved`; 3 candidate revisions (bootstrap, 1, 2); relocated copy validates with `workflow_intact` and a current approval |

## Skipped or unverified

- Planning under the `acpx` and `command` adapters is not certified live; planning nodes use
  the same dispatch path as review/product nodes, which is tested only against the
  deterministic fake acpx and fake harness.
- Concurrency is verified by the publish lock plus ledger revision checks in sequential
  tests; no multi-process race test drives two publishers at the same instant.
- Agent quality of the shipped planning prompts (scope, investigation, drafting, revision) is
  not evaluated; tests use deterministic workers.
- `pyright` diagnostics were not run (the editor language server was unavailable); ruff is clean.
