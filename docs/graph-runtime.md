---
type: Architecture
okf_spec: MOMOTRON-DOC
description: Graph runtime plan directories — issue-app plan EDN under .momotron/plans/<plan>/, one pim store per run, pinned inputs, capability gate, start/resume/rerun.
---
# Graph runtime: plan directories and runs

Status: explicit opt-in verbs (`momotron graph …`). They do not change the default YAML path,
`plans_root` or the `momotron pim` verbs; a later cutover makes them the default. They need an
installed pim release that serves contract `pim-plan-contract` v1 (see
[installed release](pim-backend.md#using-an-installed-pim-release-supported)).

## Layout

```text
<project>/.momotron/plans/<plan>/
  plan.edn                   current issue-app definition; edit it while planning
  revisions/<digest>.edn     every validated revision, named by its pim semantic sha256
  runs/<run-id>/             <run-id> is <UTC date>-<NN>, e.g. 20261122-01
    run.json                 run record, written last (a run without it is never reopened)
    inputs/                  plan.edn, processes/<id>/ (roles, scripts), tools/, guidance/, manifest.json
    store/                   the run's single Ladybug store, ladybug:runs/<run-id>/store
    attempts/<attempt-id>/   packet.json, attempt.json, stdout/stderr, ack.json (see Steps)
    artifacts/               reserved for execution
```

Relative `file:` and `ladybug:` DSNs resolve against the plan directory, never the current
directory, and `run.json` records them relative, so the plan directory carries its own paths.

## Verbs

| Command | Effect |
| :-- | :-- |
| `momotron graph list` | plans found at `<project>/.momotron/plans/*/plan.edn`, with their runs |
| `momotron graph new <plan> [--template FILE]` | create the plan directory with a starting `plan.edn` ([example](../skills/momotron/examples/graph-plan/plan.edn)) |
| `momotron graph validate <plan>` | capability gate, `doc validate`, snapshot `revisions/<digest>.edn` |
| `momotron graph start <plan> [--revision current\|DIGEST] [--guidance FILE --rationale TEXT] [--process-dir ID=DIR]` | create the plan's first run and store |
| `momotron graph resume <plan> [--run ID]` | reopen the latest (or named) run's same store; report ready nodes |
| `momotron graph rerun <plan> [--run ID] [--revision source\|current\|DIGEST]` | explicit rerun: a fresh run id and store |
| `momotron graph show <plan>` | revisions and runs, offline |
| `momotron graph binding` | the binding in use, its contract, manifest digest, source revision and whether it is supported |

`<plan>` is a plan name or a plan directory path.

## Start

1. **Capability gate.** Read `pim.capabilities()` and require contract `pim-plan-contract` v1
   and `graph_mount@1`, `invoke@2`, `run_outcomes@1`, `attempt_identity@1`, `guarded_close@2`,
   `repeat_rounds@1`, `export_restore@1`, `offline_inspection@1` (a higher capability version
   satisfies a lower requirement). Otherwise fail with `pim-capabilities-unsupported`, listing
   each missing or too-old capability, the required and observed versions and the observed
   `manifest_sha256`. Nothing is created.
2. **Validate.** `doc validate` must report an issue-app definition. Pim's diagnostics are
   returned (`pim-*` errors with `detail.pim.diagnostics`) and nothing is created otherwise. The
   revision is snapshotted in `revisions/`.
3. **Run.** Allocate `runs/<run-id>/`, copy the revision to `inputs/plan.edn`, create the store
   and mount the plan into it (`Pim.graph_mount … --as plan`, ADR 0015). Each process a task
   invokes (`:process`) is copied with its roles and scripts into `inputs/processes/<id>/`,
   validated and mounted into the same store under its id. Guidance files given with
   `--guidance` are copied into `inputs/guidance/` with their source path, repository, Git
   revision, sha256 and rationale. Policy resolution is a later item; the snapshot is its input.
4. **Pin.** `inputs/manifest.json` records the plan digest and source sha256, mount digests,
   app hashes, per-file process and role digests, the bundled tool registry and script digests
   (`bundled_tools`), the guidance snapshot, and tool versions: the
   pim contract, manifest sha256, source revision, binding file, native library and owner
   sha256, the Momotron version and Git revision, and Python. `run.json` records the store DSN
   and its `store_uuid`, the plan digest and the manifest's own sha256, and is published last.
   Any failure stops the store owner and removes the run directory.

`start` refuses with `run-exists` when the plan already has a run: reopen it with `resume`, or
ask for a new one with `rerun`.

## Resume and rerun

`resume` passes the same gate, reopens the recorded store, checks that its `store_uuid` matches
`run.json` and that the pinned plan mount is present, then reports the issue-app ready nodes.
It never creates a store. Restarting a controller or continuing a conversation is a `resume`.

`rerun` allocates a new run id and a new store. By default it re-executes the source run's
pinned plan revision; `--revision current` uses the edited `plan.edn` and a digest selects any
validated revision. `run.json` records `rerun_of` (`run_id`, `plan_digest`, `store_uuid` of the
source). Earlier runs and stores are left untouched.

## Steps: bundled tools and agents

A process task names who does it. The process EDN owns sequencing, routes, repetition
(`:rework {:max_cycles N}`), roles or instructions, tool ids, arguments and accepted outputs;
Momotron resolves and runs them ([`graph_tools`](../skills/momotron/scripts/momotron_lib/graph_tools.py)).

```clojure
(task check  {:executor {:kind :tool :tool "adr-index-check"
                         :args {:index "docs/adr/README.md" :adr_dir "docs/adr"}
                         :limits {:timeout 30}}})
(task record {:executor {:kind :tool :tool "index-entry"
                         :args {:index "docs/INDEX.md" :key "adrs" :text "{param:summary}"}}
              :checks [{:name "adr-links" :tool "adr-index-check"
                        :args {:index "docs/adr/README.md" :adr_dir "docs/adr"}}]})
(task review {:executor {:kind :agent :role "agents/reviewer.md"}
              :accepts {:verdict {:type :string :required true}}})
```

**Registry.** Tool ids resolve only against Momotron's bundled registry,
[`skills/momotron/tools/registry.json`](../skills/momotron/tools/registry.json): per tool, a
PEP 723 script, version, mode (`read-only` or `write`), typed arguments (`path`, `string`,
`integer`, `boolean`), an `argv` template, the accepted output shape, limits (`timeout`,
`max_output_bytes`) and, for write tools, a postcondition flag. Bundled tools:

| Tool | Mode | Does |
| :-- | :-- | :-- |
| `adr-index-check` | read-only | every `NNNN-*.md` ADR is titled and linked from the index; every relative index link resolves |
| `index-entry` | write | ensures one `- <key>: <text> <!-- op:<operation-key> -->` line in an index file; `--check` is its postcondition |

**Before anything runs.** An unknown tool id (`tool-unknown`), an undeclared, missing or
mistyped argument, or a path outside the workspace (`tool-args-invalid`), and a registry entry,
bundled script or pinned copy whose digest differs from the one pinned at run start
(`tool-digest-mismatch`) are refused before the occurrence is claimed. A task's `:limits` can
only lower the registry's.

**Running.** The pinned copy runs as `uv run --no-project --offline --script SCRIPT ARGV…`
without a shell, in the workspace, with `path` arguments passed workspace-relative. The script
prints one JSON object. A timeout, oversized output, non-JSON output or output that does not
match the declared shape fails the attempt, as does a non-zero exit. `:checks` run read-only
tools after a successful step; a failed check fails the attempt.

**Write tools.** The operation key is derived from the run, store, process run, element, tool
and arguments, not the attempt. The postcondition is checked first; if it already holds, the
edit is not repeated and the attempt records `already-applied` with the same outputs. After an
apply the postcondition must hold. A retry after a lost acknowledgement therefore changes the
file once and submits the same result digest.

**Agents.** `agent_packet` writes an attempt-scoped `packet.json` with the pinned role's path,
sha256 and text (verified against the run inputs) or the inline instructions and their sha256,
the parameters and the accepted output shape. The returned
`{"status", "summary", "outputs"}` is validated against `:accepts`; a malformed result fails the
attempt. Dispatching to a real agent session is a later item.

**Submission.** Every outcome goes to pim with its attempt and `result_sha256`
(`pim.result_digest`): `run complete` with the outputs and a deterministic result (tool,
version, script digest, arguments, operation key, check results), or `run fail` with the
reason. An identical repeat is acknowledged with `replayed: true` and writes nothing. Pim's
refusals surface as `pim-stale-attempt`, `pim-unknown-attempt`, `pim-result-conflict` and
`pim-result-digest-mismatch`; Momotron itself refuses to work an attempt that is unknown or
superseded (`unknown-attempt`, `stale-attempt`). A failed attempt is retried or exhausted by
pim's rework budget; nothing advances the occurrence except an accepted completion.

**Evidence** in `runs/<run-id>/attempts/<attempt-id>/`: `packet.json`; `attempt.json` (argv,
exit status, seconds and byte counts of each script run, limits, postcondition before/after,
operation key, checks, sha256 of every path argument after the step, outputs, result digest);
`stdout-N.txt` and `stderr-N.txt`; `ack.json` (pim's acknowledgement and `replayed`); and for
agents `result.json`.

## Planning and validation (foreground)

The calling session drives planning one packet at a time
([`graph_planning`](../skills/momotron/scripts/momotron_lib/graph_planning.py)). Every run store
also holds the bundled planning definitions from
[`skills/momotron/graph/`](../skills/momotron/graph/), pinned in `inputs/` at run start: the
`planning` issue namespace and the `plan-validation`, `plan-research` and `plan-experiment`
processes. These process ids are reserved.

| Command | Effect |
| :-- | :-- |
| `momotron graph plan-next <plan>` | the next packet (`work-ready`, exit 10), an intervention (`blocked-human`, 11) or `completed` (`state: validated`) |
| `momotron graph plan-submit <plan> --attempt A [--result FILE]` | validate and submit the foreground's result for a packet |
| `momotron graph plan-revise <plan> --dispositions FILE` | snapshot the edited `plan.edn` as the next revision; every open finding needs `fixed`, `rejected` or `deferred` |
| `momotron graph plan-status <plan>` | revisions, validation attempts with their round history, findings with dispositions, interventions |
| `momotron graph interventions <plan>` / `answer <plan> --request R --generation G --choice extend\|stop --actor NAME` | open requests; a human answer |
| `momotron graph research <plan> --question Q` / `experiment <plan> --question Q --input FILE` | invoke research or an experiment for the latest revision |
| `momotron graph provenance <plan>` | each revision's research/experiment runs and artifacts, with each file re-hashed |

**Validation.** `plan-validation#validate` is invoked (`Pim.invoke`, hook `validation`) for the
epic `planning#planning`. Its `rounds` task declares `:repeat {:max_rounds 3 :independent true}`,
so each round is a separate run (`Pim.repeat`) bound to one plan digest. A round has a reviewer
packet, then a red-team packet that does not include the reviewer's output, then the bundled
`findings-check` tool and a gateway (accept, revise or exception). The check fails, so the round
cannot route, when a finding has no subject or disposition. After a revise verdict the
foreground gets a `revision` request listing the open findings. `plan-revise` records the new
revision and the dispositions, and the next round runs both reviews on the new digest. A result
for an older digest is refused with `stale-subject`, and pim cancels the old round.

**Interventions.** When the series exhausts, the validation run ends `exception`. Momotron then
persists an intervention node in the `planning` namespace (request id, generation = validation
attempt, reason, subject digest) before reporting `blocked-human`, so a new process sees the
same request. `answer` must name the current generation (`stale-generation` otherwise).
`extend` starts the next validation attempt (`invoke --retry`) with a fresh round budget.
`stop` ends validation. The actor must be the human operator's name.

**Research and experiments** are invoked with the latest revision node as owner. Their agent
packets carry the question and the outputs of earlier steps. The experiment's measurement is
the bundled `text-metrics` tool, run in the experiment's own workspace under
`artifacts/experiments/<run>/workspace/`. On success Momotron writes `report.md` and
`sources.json`, or `observations.json` (hypothesis, input digests, tool id, version and script
digest, observations, interpretation, `supported`), under `artifacts/`. Each file is referenced
from the revision node as `file:<path>#sha256=<digest>`. A negative experiment result is still
evidence.

## Store owners

A Ladybug store is served by a per-store pim owner process. The verbs stop an owner they started
before returning, so a CLI call leaves no process behind; an owner that was already running (for
example a controller's) is left running. The binding has no owner lifecycle call, so Momotron runs
the binding's own bundled, verified `pim-owner` (`native_identity().owner.path`) for `status` and
`stop`.

## Not yet

Execution scheduling, `graph.edn` and `result.edn` export, ACPX sessions, policy hooks and the
switch of defaults are later items of the graph runtime plan. `start` has no lock against two
concurrent `start` calls on the same plan beyond the exclusive run-directory allocation.
