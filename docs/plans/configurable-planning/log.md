# Execution log

## Independent acceptance review — corrections required

The implementation is not yet accepted despite the parent-confirmed 236 passing tests and clean Ruff. See [acceptance-review.md](acceptance-review.md) for the verdict, source references and recommendations, and [acceptance-reproductions.md](acceptance-reproductions.md) for temporary-bundle probes.

Parent independently reproduced publication overwriting a newly locked product definition, bound-review approval surviving planning cancellation, long-request CLI failure and rejection of a pre-draft repository binding. Source review also confirmed conflicting staged-draft instructions and collision-prone acpx session names. Publication rename-boundary/power-loss durability is an additional unverified concern. No application fixes were made during review.

Session investigation confirmed one retained ACP prompt/load and no recorded Pi compactions in the implementation turn; repeated reorientation was not evidence of actual restarts. Updated [process-observations.md](process-observations.md) with final tests, lifecycle counts and reported context usage. Recommended follow-on: acceptance fixes, live trial, structured progress/supervision, bounded group/role session reuse, then an optional persistent acpx advisory controller behind runner-enforced authority. Review agents completed; no implementation session was started.


## Implementation complete — certification

All six stages are implemented; application changes remain **uncommitted** (no push, no publish).

Commands run on the final tree (output read):

| Command | Result |
| --- | --- |
| `uv run pytest -q -rs` (Python 3.13.11) | 236 passed, 0 skipped |
| `uv run --python 3.12 --isolated --with pytest --with pyyaml --with playwright==1.65.2 --with ruff pytest -q -rs` | 236 passed, 0 skipped |
| `uv run ruff check .` | All checks passed |
| `uvx yamllint -c .yamllint.yaml skills/momotron/processes skills/momotron/examples` | clean |
| Installation (inside the suite): `npx -y --package=skills@1.8.1 skills add <checkout> --skill momotron --copy` | exit 0, 91 files; installed copy starts planning from `catalog:planning` without the checkout |
| uvx wheel (inside the suite) | `plan start` / `next` served from the packaged catalog |

CLI end-to-end planning (`tests/test_e2e.py::test_planning_lifecycle_through_the_cli`): 42 separate processes; rounds `revision-requested` → `approved`; candidate revisions 0, 1, 2; relocated bundle validates with intact workflow digest and current approval.

Changed areas: `momotron_lib/{schema,config,bundle,graph,ledger,runner,adapters,render,verbs_run,verbs_bundle,cli}.py`; new `planning.py`, `verbs_plan.py`; seven planning catalog processes; `planning-review` 1.1.0 (`approval_gate`); `agents/reviewer.md` (drafter, reviser, conformance-reviewer, red-team-reviewer root prompts removed; backups were kept only in the session scratchpad); `examples/` (wrapper and replacement) packaged via `pyproject.toml`; `.yamllint.yaml` (new; the shipped YAML already exceeded yamllint's 80-column default); `[tool.pyright]` paths in `pyproject.toml`; SKILL.md rewritten as a thin guide; SPEC.md (REQ-MOMO-014 + amendments, logged), docs/architecture.md, README.md, docs/okf-profile.md, docs/requirements-matrix.md, docs/handoff.md, docs/validation/configurable-planning.md (new), bootstrap.md pointer; tests: `test_planning.py` (24), a CLI e2e, installation/handoff/skill/coverage updates.

Intentional behaviour changes recorded in SPEC: a reject at the review approval gate yields `rejected` (was `revision-required`; one existing assertion updated); review approval requires the designated gate; ledger schema 2 with explicit v1 upgrade; the installation test uses the npm-12 `--package` form (fixes the 3 baseline errors).

Working-tree digest (bootstrap handoff command, additionally excluding `docs/plans/configurable-planning/`): `157c568ee434b6198018eb37886c25ba3fe5cfe68df7087524dddb52b53de7d4` over 126 files.

Limitations: planning under live acpx/command adapters is uncertified; no simultaneous multi-process publish race test (serialization is by lock + revision checks, tested sequentially); shipped planning prompts are not quality-evaluated; pyright not run (language server unavailable). Pending authorizations: committing and pushing application changes; live adapter certification.

## Implementation in progress — design decisions and runtime milestone

Baseline before edits: `uv run pytest` 207 passed, 3 errors (all in `tests/test_installation.py`: `npx -y skills@1.8.1` fails with `sh: skills@1.8.1: command not found` under npm 12.2.2 / node 24.20.0); `uv run ruff check .` clean.

Decisions (concrete design within plan.md):

| Area | Decision |
| --- | --- |
| Planning identity | `plan start` freezes the planning and revision processes into `planning/workflow/` with their own `closure.yaml`. A planning run's `digest` is the workflow digest (all files under `planning/workflow/`), not the definition digest. `planning/` is outside the definition digest, so candidate publication never invalidates planning attempts; a changed workflow fails planning verbs with `workflow-changed`. |
| State | Ledger schema 2 adds `state.planning` (status, rounds, candidate + history, publication intent, questions, authorization, budget). Schema-1 ledgers are upgraded in memory on read with `migrated_from: 1`; approvals, runs and attempts are not reinterpreted. |
| Process model | Process `kind: planning`; executor `kind: builtin` with `op: publish-candidate` or `review-candidate`; node `candidate: stage`. These are valid only in planning graphs; planning processes cannot be plan steps or review processes. Graph validation requires each publish to follow a staging node and each review-candidate to follow a publish. |
| Drafting | A staging node's claim copies `plan.yaml` + `plan-assets/` into `execution/attempts/<id>/candidate/`. On submit the runner copies it to `validated/`, freezes its process closure there with resolved config, validates it and records `staged` (base revision, digest) plus a `candidate-valid` check the controller must honour. |
| Publication | Runner-owned: under `execution/.publish.lock` (outer) and the ledger lock, the runner checks base revision = current candidate revision and disk digest = recorded candidate digest (else blocks with `stale-candidate` / `definition-drift`), snapshots `new/` and `old/` under `planning/publications/NNN-*`, records a prepared intent, swaps members, then commits revision N+1. Recovery (run/resume): disk = staged → commit; every member matches old or new and `new/` verifies → roll forward; else conflict, attempt interrupted, human recover. |
| Review | `review-candidate` opens a review run bound to the planning attempt only under recorded human authorization (`plan start --authorize-review` or `plan authorize`); otherwise the round waits and a human `review start` binds to the ready node. Outcomes map approved / revision-required / rejected → approved / revision-requested / rejected. Superseded review → retry within rework, then block. |
| Approval authority | A review process names its product approval gate (`approval_gate`; inferred only when exactly one root gate offers approve). Only that gate's approve records approval (`authority: designated-gate`). A reject selection now ends the review run `rejected` (previously `revision-required`); `tests/test_runner.py` updated accordingly. Planning runs never record approval. |
| Rounds | Revision is a new planning run per round (`revision/` prefix, `revision_process`), never a graph cycle. Budget `max_revision_rounds` (default 3) + human `plan extend`; persists in the ledger. Rejection, stopped scope and exhaustion wait for `plan revise` / `plan extend`. |
| Questions | A planning result's `outputs.questions` registers durable questions; the rules controller blocks and `accept` is refused while any is open; only `plan answer --actor <human>` resolves them, releasing the node to re-run with answers in `packet.planning.questions`. |
| Prompts | Lifecycle prompts live in their process bundles; root roles are `worker`, `controller`, `reviewer`; legacy names `conformance-reviewer`/`red-team-reviewer` resolve to `reviewer.md`. |

Milestone: an in-process smoke run (objective-only start → scope gate → staged draft → publish → human review start → revision requested → revision round → authorized review → designated-gate approval → product run completed) succeeded. Remaining: render, SKILL/docs, examples/packaging, behavioural tests, installation fix, certification.

## Handoff prepared

The operator authorized planning and implementation in a fresh Pi session using Opus 5.5, and explicitly included SPEC.md and docs/architecture.md updates. The implementation plan is plan.md in this directory.

Created acpx session `momotron-configurable-planning` (record `6ba948fd-88c1-493e-82b5-e642af99559c`, ACP session `01a1dc9e-1f02-7079-8020-b69972ae7844`). ACP rejected the shorthand `opus-5-5`; it accepted the advertised model `magpie/claude/claude-opus-5-5`.

No application edits were made during preparation. The repository initially had no commits and all application sources were untracked. Only this plan directory is included in the bookkeeping commit. The implementation session owns subsequent source and documentation edits.
