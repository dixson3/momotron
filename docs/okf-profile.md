---
type: Profile
okf_spec: MOMOTRON-DOC
description: Historical OKF profiles used by the retired YAML plan and process bundles.
---
# Historical Momotron OKF profiles

This reference describes the archived YAML bundles under `.momotron/plans/`. Active plans use EDN definitions and a PIM store per run. See the [graph runtime guide](graph-runtime.md) for the current layout.

momotron bundles follow the OKF folder model — a reserved `index.md` listing members, a
reserved newest-first `log.md`, and typed documents — with YAML definitions. These are
momotron's own profiles (`MOMOTRON-PLAN`, `MOMOTRON-PROCESS`); they are **not** claimed to
pass yoshiko-flow's `yf-plan` Markdown checker.

## Metadata conventions

- The profile expects `type`, `okf_spec` and `description` in Markdown frontmatter. Captured originals such as [render-contract.md](../.momotron/plans/render-readability/plan-assets/render-contract.md) can retain their original heading without frontmatter.
- Machine YAML (`plan.yaml`, `process.yaml`, `closure.yaml`) carries root keys
  `schema_version`, `id`, `type` and `okf_spec` instead of frontmatter delimiters.
- `index.md` lists only members that exist; `log.md` entries are `- <ISO date> <event>`.

## MOMOTRON-PLAN bundle

| Member | Kind | In definition digest |
| :-- | :-- | :-- |
| `index.md` | reserved listing | no |
| `log.md` | reserved history (projection of the ledger) | no |
| `plan.yaml` | definition (`type: Plan`, `okf_spec: MOMOTRON-PLAN`) | yes |
| `context.md` | environment snapshot (`type: Environment`) | no |
| `references/` | captured inputs | no |
| `reviews/` | review passes and imported feedback | no |
| `plan-assets/` | long descriptions and attachments | yes |
| `processes/` | frozen process closures + `closure.yaml` | yes |
| `planning/workflow/` | frozen planning workflow closure + `closure.yaml` (workflow digest) | no |
| `planning/publications/` | per-publication `new/` and `old/` definition copies (audit and crash recovery) | no |
| `execution/` | `state.json` ledger, packets, results, receipts | no |
| `plan.html` | rendered view with embedded comments | no |

### `plan.yaml` (schema_version 1)

```yaml
schema_version: 1
id: plan-example
type: Plan
okf_spec: MOMOTRON-PLAN
title: Example
objective: ...
motivation: ...
scope: {include: [...], exclude: [...]}
environment: {tools: [...], assumptions: [...]}
bindings: {repo: {description: target checkout}}   # logical names only
review_process: planning-review
epics: [{id: e1, title: ...}]
steps:
  - id: s1
    epic: e1
    title: ...
    description: ...            # or description_asset: plan-assets/s1.md
    type: task                  # task | process | gate
    executor: {kind: agent, role: worker}          # or {kind: script, argv: [...], cwd: bundle|<binding>, env: [NAMES]}
    depends_on: []
    inputs: []
    outputs: []
    checks: [{argv: [...], cwd: bundle}]
    rework: {max_cycles: 2}
  - id: s2
    type: process
    process: research
    params: {question: ...}
    depends_on: [s1]
criteria: [{id: c1, text: ..., verified_by: [s2]}]
```

## MOMOTRON-PROCESS bundle

| Member | Kind |
| :-- | :-- |
| `index.md`, `log.md` | reserved |
| `process.yaml` | definition (`type: Process`, `okf_spec: MOMOTRON-PROCESS`) |
| `context.md` | purpose and usage |
| `agents/*.md` | role prompts referenced by nodes |
| `scripts/*` | script assets referenced by nodes |

### `process.yaml` (schema_version 1)

```yaml
schema_version: 1
id: research
type: Process
okf_spec: MOMOTRON-PROCESS
version: 1.0.0
kind: general                  # general | review | planning
title: Research
parameters: {question: {type: string, required: true}}
inputs: []
outputs: [report]
nodes:
  - {id: start, type: start}
  - {id: retrieve, type: task, executor: {kind: agent, role: agents/retriever.md}}
  - {id: assess, type: gateway, outcomes: [enough, more], default: enough}
  - {id: approve, type: gate, outcomes: [approve, reject]}
  - {id: done, type: end}
edges:
  - {from: start, to: retrieve}
  - {from: retrieve, to: assess}
  - {from: assess, to: done, outcome: enough}
```

Review processes (`kind: review`) may name their product approval gate with
`approval_gate: <root gate id>`; without it exactly one root-level gate offering `approve` is
required. Planning processes (`kind: planning`) may additionally use:

```yaml
  - {id: draft, type: task, candidate: stage, executor: {kind: agent, role: agents/drafter.md}}
  - {id: publish, type: task, executor: {kind: builtin, op: publish-candidate}}
  - {id: review, type: task, executor: {kind: builtin, op: review-candidate}}
```

A `candidate: stage` node drafts into its attempt's `candidate/` directory; `builtin` nodes
are performed by the runner and cannot be claimed or submitted. Each publish must follow a
staging node and each review-candidate a publish.

## Ledger (`execution/state.json`, schema_version 2)

Top-level keys: `schema_version`, `revision`, `plan_id`, `locked_digest`, `approvals[]`,
`planning` (null, or the planning lifecycle below), `runs{}` (keyed by run ID; each with `kind` planning|review|product, `digest`, `process_digest`,
`nodes{id: {state, attempts, selection}}`, `status`), `attempts{}` (keyed by attempt ID with
`state`, `packet`, `result`, `receipt`, `decision`), `decisions`, `events` and `observations[]`.
A gate node stores its `gate` under `runs[run].nodes[node]`. See the read-only [historical ledger](../.momotron/plans/render-readability/execution/state.json#L705).

Approvals bind to the recorded digest. A designated-gate approval also records
`authority: designated-gate`, `gate` and, during planning, `candidate_revision`.

`planning` keys: `status` (`active`, `approved`, `rejected`, `stopped`, `candidate-ready`,
`revision-exhausted`, `cancelled`), `planning_process`, `revision_process`,
`workflow_digest`, `objective`, `params`, `started_by`, `review_authorization` (`actor`,
`evidence`, `at`, or null), `max_revision_rounds`, `extensions`, `extension_log[]`,
`rounds[]` (`n`, `kind` planning|revision, `run`, `process`, `outcome`, `review_run`,
`candidate_revision`), `candidate` and `candidate_history[]` (`revision`, `digest`, `source`
bootstrap|publish|adopted, provenance), `publication` (prepared intent or null),
`publication_conflicts[]`, `questions{}` (`node`, `run`, `attempt`, `text`, `status`,
`answer`) and `decisions[]` (human authorize/revise/cancel records). Planning runs carry
`process`, `prefix` (`planning/` or `revision/`) and `round`; their `digest` is the workflow
digest.
