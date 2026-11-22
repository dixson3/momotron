---
type: Architecture
okf_spec: MOMOTRON-DOC
description: Optional PIM EDN backend — PIM owns plan/process semantics and state, Momotron executes; build, configuration, call flow, field mapping and gaps.
---
# Optional PIM EDN backend

Status: optional backend, off by default (`backend: yaml`). It is enabled per project with
`backend=pim` and used only through the separate `momotron pim` verbs; it needs a
`pim` binding (an installed release or a local build). The default YAML path (`plan.yaml`, `process.yaml`, the bundle ledger) is
unchanged, and no YAML support is removed.

**Cutover decision (momotron-graph-runtime, 2026-11-22).** The `momotron pim` verbs and their
per-file document-instance workspaces are **kept as a legacy backend and not migrated** to the
versioned pim operations: the graph runtime (`docs/graph-runtime.md`) is that migration, built
on invoke, attempt identity, guarded close, repeat rounds and export/restore in one store per
run. The legacy backend keeps working against release a143f3a (its ADR 0017 outcome handling was
updated); it gets no new features. To move a plan, convert its YAML definition with
`momotron convert <bundle> --name <plan>` (or `momotron pim convert` for a single file) and run it
as a graph plan; existing `momotron pim` workspaces finish on this backend.

## Ownership

| Concern | Owner |
| :-- | :-- |
| Plan validation, instantiation, dependency readiness (issue app) | PIM |
| Process activation, gateway routing (`outputs.route`, else `:default`), skipping | PIM |
| Run / occurrence / attempt identity; process-task rework budget; durable state | PIM |
| Packets, dispatch to a worker or script, acceptance checks, `{param:…}` binding | Momotron |
| Accept-or-retry rules (Momotron's `rules_controller`) reported via `run-complete` / `run-fail` | Momotron → PIM |

Momotron calls PIM only through the native Python binding's document API (`pim.doc_*`). It
never uses the low-level `Store` facade (pim #47) and launches no PIM subprocess. No graph or
application semantics are reimplemented in Python; `pim_convert.py` only *writes* EDN (editor
tooling).

## Using an installed pim release (supported)

A pim release installs its binding at `~/.local/share/pim/releases/<rev>/pim-py/site` (the CLI
`~/.cargo/bin/pim` points at the same release). Point Momotron at it with config `pim.site`, in
the user config `~/.config/momotron/config.json` (or a project `.momotron/config.json`):

```json
{"schema_version": 1, "pim": {"site": "/Users/<you>/.local/share/pim/releases/a143f3a980f1/pim-py/site"}}
```

`MOMOTRON_PIM_SITE` overrides it for one shell (the tests use it). Every entry point — the
`momotron pim` verbs and the graph runtime's `momotron graph` verbs — resolves the binding the
same way. `momotron pim binding` (no argument) and `momotron graph binding` report the loaded
`file`, the `contract` it serves, the capability `manifest_sha256` and the pim
`source_revision`; `graph binding` also says whether the release supports the graph runtime
(see [graph runtime](graph-runtime.md)). No build is needed.

## Building the binding from a checkout (local only, nothing published)

```bash
# from a PIM checkout: build the abi3 wheel and unpack it under target/pim-py/site
uv run crates/pim-py/scripts/build_native.py --release
# or, from Momotron, which runs the same script and prints the site directory:
uv run momotron pim binding /path/to/pim [--build]
export MOMOTRON_PIM_SITE=/path/to/pim/target/pim-py/site
```

The binding is located, in order: an explicit site (`MOMOTRON_PIM_SITE`, else config
`pim.site`) is imported from that path directly, without changing `sys.path`; otherwise an
importable `pim` is used if it has the document API; otherwise
`<checkout>/target/pim-py/site` for `MOMOTRON_PIM_CHECKOUT` or config `pim.checkout`. An
importable `pim` without the document API falls through to the checkout. `momotron pim binding
<checkout>` reports the loaded module's `file` plus the contract, manifest digest and source
revision. Its only Python dependency, pydantic, is the optional extra
`momotron[pim]` (and is in the `dev` group so the tests run after a plain `uv sync`).

Tests: the `pim_binding` fixture uses the same lookup with a sibling `../pim` checkout as the
default. It builds the wheel (a Rust build) only when `MOMOTRON_PIM_BUILD=1`. Without a binding
the PIM tests skip; `MOMOTRON_PIM_REQUIRE=1` makes them fail instead.

## Configuration

`backend` is `"yaml"` (default) or `"pim"`. Every `momotron pim` action except `binding` and
`convert` refuses with `backend-disabled` unless the resolved config says `"pim"` (project or
user `config.json`, or `--set backend=pim`). The optional `pim` object takes `site` and
`checkout`.

## Call flow

```text
pim init PLAN.edn --out WS     doc validate → copy plan (+ plan-assets/) → doc instantiate
                               per distinct :process: copy its directory (process.edn, roles,
                               scripts) → doc validate → doc instantiate (one instance per process)
pim next WS                    in-progress steps first (resume), then doc ready (issue app):
  process step                 doc claim (plan) → doc run-start → doc set :invocation on the step
                               loop: doc run-ready; a gateway is claimed and completed with no
                               outputs (PIM routes it); a task is claimed (doc run-claim, by=
                               claimant) and handed out as a packet; run completed → doc close
  plan task                    doc claim (issue app) → momotron_attempts entry (doc set) → packet
pim submit WS --attempt A      Momotron runs the checks (runner.run_checks); succeeded + checks pass
                               → doc run-complete (outputs, result) / doc close; otherwise
                               doc run-fail (PIM: pending = retry, blocked = exhausted) /
                               plan task: reopen or status blocked
pim run WS                     the loop above with script executors run in-process
pim freeze WS                  doc freeze every instance; later calls use frozen=True
```

Attempt ids are `<step>/<element>#<n>` for process work (n is the PIM attempt number) and
`<step>#<n>` for plan tasks. `next` re-hands a running attempt to the claimant that holds it
(`resumed: true`), and reports `in-progress` to anyone else, so a closed and reopened workspace
continues with the same run, occurrence and attempt ids.

### Submission authority

`packet.json` is the worker's handoff, not authority. `submit` checks it exists but does not
read it. After ownership and current-attempt validation, `submit` rebuilds the submission
contract from PIM-owned state and canonical paths, with the same helpers `next` uses to build
the packet:

- plan task: the plan node's props (executor, `checks`, `params`) and its `momotron_attempts`
  record;
- process occurrence: the step's recorded `:invocation` and `:params`, the process element's
  props (`checks`) and the process `:parameters`;
- in both cases `working_dir`, `result_path` (`<ws>/attempts/<attempt>/result.json`) and
  `artifact_dir` come from the node and the canonical attempt directory.

Checks (argv, `cwd`, `{param:…}`, `{artifacts}`, `{result}`, `{cwd}` expansion) therefore run
as defined in PIM, the result is written only to the canonical attempt, and the recorded
`artifact_dir` is the canonical one. Editing checks, params, `working_dir`, `result_path` or
`artifact_dir` in `packet.json` has no effect. A rejected submit (`not-claimant`,
`stale-attempt`, `unknown-attempt`) writes no result and runs no check.

Coordination between workers:

- A claimed (`in_progress`) step belongs to its PIM `assignee`. Only that worker starts the
  step's run, works its occurrences, finishes an interrupted decision or submits its attempts;
  every other worker gets `in-progress`, and a submit by anyone else is `not-claimant`.
- Every plan write (`claim`, `set`, `close`) and every `run-start`, `run-claim`,
  `run-complete` and `run-fail` passes `expected_frontier` taken from a read made *before* the
  props it depends on. A write based on a stale read fails with `conflict` (exit 4); the worker
  re-reads and re-decides rather than overwriting. `_set_attempts` is such a read-modify-write.
- Plan tasks are claimed with PIM's issue-app `claim` (frontier-checked, so app rules such as
  "already assigned to someone else" apply). The attempt record follows as a separate
  frontier-checked `set`. If the worker dies between the two, the step is claimed without an
  attempt; only its assignee continues it, and its next `next` recreates the attempt.
- A failed attempt and its retry (`status open`, assignee released so anyone may claim it) or
  exhaustion (`status blocked`) are one `set`.
- A run's uniqueness comes from the assignee check (only the step's assignee starts its run)
  plus the invocation record; the `run-start` frontier only guards the process instance
  against concurrent writes. `:invocation` is written under a plan frontier check. A worker
  that started a run and then finds an invocation already recorded keeps the recorded one and
  appends its own run to `:abandoned_runs` on the step. `status` lists these and any
  `orphan_runs` (runs in a process instance that no step links to); `provenance` lists each
  step's abandoned runs.

Claimant identity. Every reply of a workspace action names the effective `claimant` and its
`claimant_source` (error replies carry both in `error.detail`); every packet carries the
claimant.

| Action | Claimant, in order |
| :-- | :-- |
| `pim run` (one long-lived worker) | `--claimant`, `MOMOTRON_CLAIMANT`, else a claimant unique to the process, `<user>@<host>:<pid>:<random6>` (`process`) |
| `pim next`, `submit`, `takeover`, `status`, … (a session of separate invocations) | `--claimant` (`flag`), `MOMOTRON_CLAIMANT` (`env`), else the workspace's session claimant, generated once and saved in `<ws>/.momotron-claimant` (`workspace-file`; listed in the workspace's `.gitignore`) |
| Library (`Workspace.next_work/run/submit`) | the argument, else the handle's own unique claimant |

One CLI session therefore loops `next` → `submit` → `next` with no flags. **Concurrent CLI
workers on one workspace must each set a distinct `--claimant` or `MOMOTRON_CLAIMANT`**:
without one they share the workspace's session claimant and are one worker to PIM, which hands
them the same attempt. The same holds for any explicit claimant.

`pim submit` submits as the session claimant and never borrows the packet's claimant;
submitting another worker's attempt is `not-claimant`. The only exception is the explicit
`--as-holder` flag, which submits as the attempt's holder as recorded in PIM (the plan attempt
record or the PIM occurrence attempt's actor, never `packet.json`) and marks the reply
with `as_holder: true` and an `AS-HOLDER:` warning.

An `in-progress` reply lists, per busy step, its `assignee`, the open attempt id and its holder,
`held_since` (epoch ms) and `held_seconds`, with a hint: pass that `--claimant` if the holder
is you, or run `pim takeover` if it is gone.

Recovery from a crashed assignee (operator-invoked):

```text
momotron pim takeover WS --step STEP --from OLD [--claimant NEW] [--expected-frontier F]
```

- `next` never resumes an open attempt held by someone other than the step's assignee: after a
  manual reassignment it returns `needs-takeover` naming the step, the old holder and its
  attempt.
- `takeover` is refused (`not-holder`) unless OLD holds the step's open attempt (or, with none
  open, is its assignee). With `--expected-frontier` it refuses (`pim-conflict`) before any
  write when the plan has moved on.
- Plan task: one frontier-checked `set` marks OLD's open attempt `abandoned` (kept, with
  `abandoned_by` and `reason`; it does not count against the rework budget), sets
  `assignee=NEW` and opens a new attempt for NEW, which NEW then receives from `next` and
  submits.
- Process step: the frontier-checked reassignment comes first and decides the winner of
  concurrent takeovers (holdership is verified inside it), so a takeover that loses is refused
  with `not-holder` before it spends anything. Only then is OLD's running PIM attempt failed
  with reason `abandoned: takeover by NEW`. PIM has no release verb (a P6 residual), so a
  takeover **spends one unit of the occurrence's PIM retry budget**. If that exhausts it, the
  occurrence becomes `blocked`; the response says `blocked: true` with a warning, and the step
  then needs human recovery like any exhausted occurrence.
- Residual window: if the takeover stops after the reassignment and before `run-fail` (crash
  or PIM error), the reply is `takeover-incomplete` ("reassigned to NEW, but OLD's attempt was
  not failed"); NEW's `next` reports `needs-takeover`, and re-running the same takeover, which
  is idempotent, finishes it. Every takeover is recorded on the step in `:takeovers`
  (`from`, `to`, `at`).
- A gateway occurrence claimed before a crash is completed (PIM routes it) on the assignee's
  next `next`; it is never handed out as a task packet.

Provenance: the plan step's `:invocation` prop names the process, the process instance, the run
id, the definition digest and who started it (process invocation). The run itself carries
PIM's own `instance-of` link and pinned `definition_sha256` (cross-run provenance). Two steps
invoking one process get two runs with disjoint occurrences in one process instance.

Errors: a `PimError` becomes a Momotron error `pim-<code>` whose `detail.pim` keeps `op`,
`code`, `document_code`, `rule`, `diagnostics`, `exit_code`, plus `summary` lines
(`file:line:col: code[rule]: message`). The CLI prints it in the normal error envelope.

## Field mapping

| Momotron YAML | PIM EDN | Status |
| :-- | :-- | :-- |
| `schema_version`, `type`, `okf_spec` | `pim` header `:format`/`:version`/`:role` | mapped |
| plan `id` | header `:id`; plan epic alias; namespace | mapped |
| plan `title`, `objective`, `motivation`, `scope`, `environment`, `bindings`, `inputs`, `outputs`, `successor_of` | props on the plan epic | mapped (data) |
| plan `review_process` | prop on the plan epic | data only — review semantics are a gap |
| plan `criteria[{id,text,verified_by}]` | prop on the plan epic | data only — `verified_by` is not resolved |
| `epics[{id,title,description}]` | `(epic …)` contained by the plan epic | mapped |
| step `epic` | `(contains …)` (parent-child) | mapped |
| step `depends_on` | `(depends-on …)` (blocks) — issue-app readiness | mapped, executed by PIM |
| step `type: task`, `title`, `description`, `executor`, `checks[{argv,cwd,timeout,name}]`, `inputs`, `outputs` | `(issue …)` task props | mapped; Momotron executes and checks |
| step `rework{max_cycles}` | prop | mapped; budget is Momotron's for plan tasks (gap below) |
| step `type: process`, `process`, `params` | task with `:process`, `:params`; PIM run per step | mapped, run by PIM |
| step `type: gate` | — | **gap** (`pim-gap` at convert) |
| step `description_asset` | prop | mapped; its `plan-assets/` text replaces the packet description |
| step `outcomes` | prop | carried in the packet (`node.outcomes`) |
| executor `allowed_operations`, `session`, `independent` | props | carried in the packet; `write_scope` / `permissions` come from the runner's helpers |
| executor `adapter: acpx` / `command` | — | **gap** (`pim-gap` at `init`); only the current session / a worker / `script` |
| step `attachments`, `default` | props | data only |
| executor `kind: builtin` (`op`) | — | **gap** (planning-only) |
| process `id`, `version`, `kind`, `title`, `description`, `inputs`, `outputs` | `(process …)` props | mapped |
| process `parameters` | `(process …)` prop | data; Momotron binds params and `{param:…}` |
| process `approval_gate`, `kind: review/planning` semantics | — | **gap** |
| node `start`/`end`/`task`/`gateway` | `start`/`end`/`task`/`exclusive-gateway` | mapped, executed by PIM |
| node `title`, `description`, `executor`, `checks`, `outputs`, `inputs`, `rework`, `outcomes`, `default`, `params`, `process` | element props | mapped |
| node `gate`, `subprocess` | — | **gap** (`unsupported_bpmn_construct`) |
| node `phase`, `candidate` | — | **gap** (planning-only) |
| edge `{from,to,outcome}` | `(sequence-flow fN …{:outcome …})` | mapped |

Converted fixtures: `skills/momotron/processes/research/process.edn` and
`.../examples/plan-with-research.edn`. `momotron pim convert` produces documents with the same
PIM `semantic_sha256` as these fixtures; the YAML originals remain the default path's input and
regression evidence.

## Known gaps and interpretations

- **Plan-task rework.** The issue app has no attempt or rework model. For plan-level tasks
  Momotron keeps the attempt records (`momotron_attempts`, journaled in PIM via `doc set`) and
  applies Momotron's own bound (retry while failures ≤ `max_cycles`), then sets
  `status blocked`. Process tasks use PIM's `run-fail` budget.
- **Ready order.** PIM's ready list is ordered by alias; Momotron's YAML runner dispatches in
  declaration order. Ready *sets* are equal; dispatch order differs only among independent
  ready steps.
- **Dependency outputs.** PIM-backed packets list the outputs of all completed work (closed
  plan tasks, completed runs, and the current run), a superset of the YAML packet's graph
  ancestors; no graph walk is done in Python.
- **Recovery.** A blocked occurrence has no PIM recovery verb; the step stays `in_progress`
  and `next` reports `blocked-human`. Since pim ADR 0017 an exhausted (or excepted) process
  run ends with a terminal `outcome` (`exhausted`, `exception`) instead of staying open;
  Momotron reads that outcome from `run-show`, leaves the step open and reports
  `blocked-human` with the outcome, its reason and the stuck occurrence. There is no PIM-backed `recover`.
- **Adapters.** The PIM backend dispatches to the current session (handoff), a supplied worker
  callable, or `script` executors. The `command` and `acpx` adapters, sessions, progress,
  supervision, review/approval and planning remain YAML-path only.
- **Orphan runs.** A crash between `run-start` and recording `:invocation` leaves an unlinked
  run; the step then starts a new run on resume. `status` reports such runs as `orphan_runs`.
- **Step ownership.** Only a step's assignee can continue it. If that worker is gone, an
  operator runs `momotron pim takeover`; for process steps this costs one PIM retry.
- **Init.** The workspace is built in a hidden sibling directory and renamed into place; a failed
  init leaves nothing and can be retried.
- **Freeze.** pim release a143f3a freezes each instance into a LadybugDB store **directory**
  (`plan.db/`, `processes/<id>.db/`), no longer an SQLite file; frozen resume is covered by
  `tests/test_pim_backend.py::test_resume_after_freeze_to_sqlite` (name kept for history). Run `pim freeze` only with every worker stopped and every other `Workspace`
  handle closed. A handle reads the workspace mode once when opened, so a handle opened before
  the freeze keeps addressing the `*.inst.edn` files. Whether PIM rejects writes to an
  instance after its freeze has not been verified. Freeze is not transactional across
  instances: it freezes the plan and each process in turn and only then records `mode: frozen`,
  so a failure partway can leave `.db` files while the mode is still `document` (not
  reproduced). Back up the workspace before freezing; if a freeze fails, restore that backup
  before retrying, and reopen all handles after a successful freeze.
- **Bindings.** `--bind NAME=PATH` at `init` is stored in `pim-workspace.json`; it is not
  re-validated per machine as the YAML ledger does.
