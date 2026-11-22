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
    inputs/                  plan.edn, processes/<id>/ (roles, scripts), guidance/, manifest.json
    store/                   the run's single Ladybug store, ladybug:runs/<run-id>/store
    attempts/  artifacts/    reserved for execution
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
   app hashes, per-file process and role digests, the guidance snapshot, and tool versions: the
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

## Store owners

A Ladybug store is served by a per-store pim owner process. The verbs stop an owner they started
before returning, so a CLI call leaves no process behind; an owner that was already running (for
example a controller's) is left running. The binding has no owner lifecycle call, so Momotron runs
the binding's own bundled, verified `pim-owner` (`native_identity().owner.path`) for `status` and
`stop`.

## Not yet

Execution, attempts, `graph.edn` and `result.edn` export, ACPX sessions, policy hooks and the
switch of defaults are later items of the graph runtime plan. `start` has no lock against two
concurrent `start` calls on the same plan beyond the exclusive run-directory allocation.
