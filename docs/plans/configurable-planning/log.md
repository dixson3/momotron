# Execution log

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
