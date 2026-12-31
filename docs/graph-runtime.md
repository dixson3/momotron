---
type: Architecture
okf_spec: MOMOTRON-DOC
description: Graph runtime plan collections, local run state, pinned inputs and archive verification.
---
# Graph runtime: plan directories and runs

For `run` and `graph execute --wait`, native mode returns the child’s persisted outcome. Agent mode records the prompt exit and reads the selected run once through a fresh planner. In a disposable Ladybug run, stopping the owner after the fake controller closed the graph caused the old waiter to exit 2 with a broken pipe. Both agent commands returned `completed` (0) after reopening. The test used real PIM and a fake controller. It stopped the verified owner after the last controller command and before the parent resumed. Losing the replacement connection during the read can still end the wait with an error.

The waiter checks the original run ID, store DSN and live UUID. It makes one fresh read, with the existing EDN lock budget. A final-observation error (2) leaves the outcome unknown. The error detail includes `stage`, `run_id`, `prompt_id` and a run-relative `receipt` path. The prompt may already have written. Inspect `momotron graph observe PLAN --run ID` in the original project before deciding how to proceed, including after EDN lock expiry. `blocked-human` exits 11, `in-progress` exits 12 and `failed` exits 1. A caller timeout (12) leaves the controller live. Detached launch returns `ok` (0).

The **graph runtime** is the execution engine. The normal verbs route graph plans here, and
`momotron graph …` exposes runtime operations directly. The installed PIM binding must support
`pim-plan-contract` v3 and the required capability versions and binding features. See the
[installation guide](pim-backend.md#using-an-installed-pim-release-supported).

## Plan selection

`plans_root` selects the plan collection. It defaults to `.momotron/plans`. For a project that
keeps plans with its documentation, set it in `<project>/.momotron/config.json` and run
`momotron init`.

```json
{"schema_version": 1, "plans_root": "docs/plans"}
```

User configuration can supply a default. A project setting takes precedence, and a per-command
`--set plans_root=docs/plans` takes precedence over both. `momotron config show` reports the
resolved path and the source of the setting. Relative roots resolve from the selected project
(`--project`, the Git root, or the current directory outside Git). `--workspace` selects the
worker checkout independently. The collection must stay within the project and clear of Git
metadata and Momotron support or state directories.

`init` prepares the selected collection and reports `plans_root`. Both `new` and `graph new`
create `plan.edn` there. `graph list` and `status` without an argument report its immediate child
directories containing `plan.edn`. An adjacent `plan.md` alone does not make a directory a graph
plan. With direct naming, an existing directory, including an archived YAML bundle, blocks
creation with that name. `plan start <plan> --actor A` can create a missing named plan and
start its first run.

A bare identifier searches the current collection. To select an existing directory directly,
use a path such as `./docs/plans/demo` or an absolute path. Relative explicit paths start from
the caller's working directory. After changing the setting, `momotron init` prepares the new
collection. An explicit path with the original `--project` reopens the old source and its
original state, even when the new collection contains a plan with the same name.

| Verb | Graph plan |
| :-- | :-- |
| `momotron status` | graph plans and their runs |
| `momotron status <plan>` | revisions and runs (`graph show`), the observer view and the validated digest |
| `momotron render <plan> [--out F]` | a self-contained `plan.html`: nodes, edges, all discovered runs across revisions |
| `momotron run <plan> [--workspace W]` | latest run via `graph execute --wait` with configured `acpx.agent`: wait for the pinned controller to complete or pause (native on a fresh run) |
| `momotron resume <plan>` | `graph resume`: reopen the same store |
| `momotron feedback import <plan>` | snapshot comments and rendered provenance under `reviews/` |

A run created before the controller role was pinned (`plan-controller`) is reported by `status`
and `resume` as `problem: process-not-pinned` with the hint `momotron graph rerun <plan> --run
<id>`; `run` refuses it with the same hint.

## Generated plan identifiers

When `plan_name_template` is set, `new`, `graph new`, and `plan start` for a missing bare alias
allocate an identifier. Existing identifiers and explicit paths still select existing plans, and
those lookups consume no sequence numbers. `graph new --template FILE` sets the EDN content.

Use each placeholder exactly once in a directory name template. Literal text around the fields
can contain ASCII letters, digits, underscores, dots, and hyphens. Field boundaries must have a
single interpretation. Requested and generated identifiers start with an ASCII letter, use the same
character set, and fit in 63 characters. Invalid names are rejected before making a plan directory.

| Field | Substitution |
| :-- | :-- |
| `{seq}` | The next positive sequence number, zero-padded to `plan_sequence_width`. The default is `3`. The setting accepts integers from `1` through `63`, subject to the complete identifier length. Width is a minimum, so `999` advances to `1000` at width `3`. |
| `{hash}` | Five independently sampled characters from `abcdefghijklmnopqrstuvwxyz0123456789`. Suffix uniqueness is probabilistic. |
| `{name}` | The requested alias, such as `demo`. |

In an empty Git project, create `.momotron/` and write `config.json` there with these settings.

```json
{
  "plans_root": "docs/plans",
  "plan_name_template": "mplan-{seq}-{hash}-{name}",
  "plan_sequence_width": 3
}
```

The shell example uses `jq` to read the CLI responses.

```bash
momotron init
created=$(momotron new demo)
PLAN=$(jq -r .plan <<< "$created")
PLAN_PATH=$(jq -r .path <<< "$created")
momotron graph list
momotron graph show "$PLAN"
started=$(momotron graph start "$PLAN")
RUN_DIR=$(jq -r .run_dir <<< "$started")
printf "%s\n" "$PLAN_PATH" "$RUN_DIR"
```

A fresh collection might report `mplan-001-k8s2q-demo`. Its `plan_file` ends in
`docs/plans/mplan-001-k8s2q-demo/plan.edn`. The reported `run_dir` is a separate, ignored path
under `.momotron/state/<key>/run/<run-id>/`. After changing `plans_root`, use
`momotron graph show "$PLAN_PATH" --project "$PROJECT"` with `PROJECT` set to the original
project directory to select that same plan.

Git worktrees share counters in `momotron/allocations/` under Git's common directory. Each
canonical collection path relative to the repository gets its own counter. The path includes the
selected project's subdirectory. Branches and naming settings share the counter for that root.
Independent clones have separate counters. Before each reservation, the allocator
checks its saved counter and matching directories in available linked worktrees. It durably
records the number before creating the directory. Deletion and creation failures can leave gaps.
A directory collision uses another number and another suffix, with a bounded number of retries.

Projects outside Git keep counters in the ignored `.momotron/allocations/` directory. Let active
plan creators finish before running `git init`. On the next allocation in that checkout, the
allocator takes the higher of its saved local and shared Git counters, even after deleting the
plan directory or when a creation failed after reserving a number. Keep allocation state and new
run records local.

## Layout

The plan directory holds the source definition. Its **state base** depends on the resolved
source path. For a source under `.momotron/plans/`, the plan directory is also its state
base. For any other source the base is `.momotron/state/<key>/` in the selected project. The
key is the full SHA-256 of the canonical project-relative POSIX directory path. An explicitly
selected external source uses a separate key domain based on its canonical absolute path.
Equivalent source paths share state. Namesakes in different directories have separate state. `render` lists discovered runs across revisions alongside the selected graph.

| Path | Contents and Git scope |
| :-- | :-- |
| `<collection>/<plan>/plan.edn` | Trackable source definition. Adjacent authored notes such as `plan.md` are independently trackable. |
| `.momotron/plans/<plan>/revisions/`, `plan.html`, `reviews/` | Default-plan validation snapshots, review page and feedback. These can be tracked. |
| `<custom-state>/run/.plan/` | Custom-plan revision snapshots, automatic review page and feedback. This directory is local. Explicit `render --out` still selects its output file. |
| `<state-base>/run/<run-id>/` | New runs, including published records and per-run acceptance notes under `revisions/`. The entire run is local. |
| `.momotron/plans/<plan>/runs/<run-id>/` | Historical default-plan runs reopen in place. New runs use `run/`. |
| `.momotron/cache/` | Local reusable files. |

Run IDs use a UTC date and sequence, for example `20261122-01`. Use the reported `run_dir`
from `graph start`, `graph resume` or the controller packet to address a particular run. Relative store and mount DSNs
bind to the state base and use the actual `run/` or historical `runs/` prefix.

`momotron init` maintains anchored run and cache exclusions in `.momotron/.gitignore` and
plan lock and temporary rules for an external collection in a separate project `.gitignore`
block. Re-run `init` after upgrading or switching roots. It preserves authored rules outside
the markers and reports `gitignore-malformed` for mismatched markers and `gitignore-unreadable`
for an unsafe or unreadable ignore file. Run creation warns about stale rules or exposed run
state. When an effective Git rule hides a candidate `plan.edn`, creation reports `plan-ignored`
with the rule's file, line and pattern. Narrow that rule to state paths or add the reported
anchored exceptions for the definition and default revision snapshots. The managed rules
allow ordinary plan names such as `run` and `runs`.

Git ignore rules affect untracked files. Upgrading leaves existing tracked history in the
index. For new runs, a clean clone contains tracked sources and settings, and execution in
that clone starts with a fresh run. Keep published records as local copies.

| Contents in the reported `run_dir` | Role |
| :-- | :-- |
| `run.json`, pinned `inputs/`, indexed attempts, artifacts, controller and session records, notes and evidence | Portable record material. Keep the exact bytes of the indexed files. |
| `graph.edn`, `archive.json`, `result.edn` | Publication outputs. The graph export and digests support offline verification and restoration. |
| `store/`, `controller.json`, `graph.partial.edn`, `control.json`, `snapshot.json`, `handoffs.json`, `owned/`, `attempts/*/verification.json`, locks, caches and temporary files | Live or intermediate state outside the portable index. |

Before publication, the store holds the run's graph and is needed for live `status`, `resume`
and `graph observe`. After publication, an archive copy with the graph export and indexed
files verifies and restores without the live store. `graph restore` creates a fresh store
from the verified export.

Graph records use `{{momotron:NAME}}` to stand for an absolute path base. A token can be
followed by a path under that base.

| Token name | Base |
| :-- | :-- |
| `run` | The run directory |
| `plan` | The source plan directory |
| `project` | The selected project root |
| `state` | The plan's local state base |
| `workspace` | A workspace outside the project, discovered from the run's packets or session receipts, or supplied to publish |
| `skill` | The Momotron skill root |
| `python` | An interpreter named by a controller verb in the run's packets |
| `home` | The publisher's home directory |

A new run records tokenized process and guidance sources, including the guidance repository,
in its pinned `inputs/manifest.json`. It identifies the PIM binding by its build and digests.
Policy decisions, gates and mounted guidance record a tokenized policy source. An earlier run
keeps its pinned manifest and digest. While a run is unpublished, its controller and worker
packets, prompts and logs can contain absolute paths. Publication rewrites those files in
place. The legacy bundle engine is outside this graph archive format.

## Run store backends

A run keeps its graph in `store/` under its reported `run_dir`. New runs use `run/<run-id>/`.
Historical runs keep their recorded `runs/<run-id>/` DSNs.

| | EDN (default) | Ladybug |
| :-- | :-- | :-- |
| Store DSN in `run.json` | `edn:run/<run-id>/store/store.edn` | `ladybug:run/<run-id>/store` |
| Files in `store/` | `store.edn` (a header, then one line per command) and `store.edn.lock` | the journal, the native graph and owner state |
| Process | none: each PIM call opens the file under an advisory lock | a per-store `pim-owner` ([Store owners](#store-owners-ladybug)) |
| Needed from the binding | `backends.edn` writable, with `runs` and `graph_export` (`pim-plan-contract` 3) | the runtime contract and capabilities |
| `graph rebuild` | refused (`rebuild-not-applicable`) | rebuilds the native graph |

`start` and `rerun` take the backend from config `pim.store`, in `.momotron/config.json` or the
user config. The value is `"edn"` or `"ladybug"`, and `"edn"` when it is not set.

```json
{"schema_version": 1, "pim": {"store": "ladybug"}}
```

Every other verb takes the backend from the store DSN in `run.json`, so a run keeps its backend.
A Ladybug run created before EDN was the default resumes, publishes, restores and rebuilds as
before. `rerun` creates its new run on the configured backend. Momotron does not convert a run
from one backend to the other.

Momotron creates an EDN store with an inline log and never compresses it. `pim compress` discards
the individual events, and a published run exports every command from genesis. `result.edn`
records whether the export does (`graph.from_genesis`).

**Gate.** Every verb that creates or opens an EDN run store first checks `backends.edn` as in the
table. When the EDN backend is the only missing requirement, `pim-capabilities-unsupported`
suggests `pim.store` set to `"ladybug"` for new runs. `graph binding` lists the supported
backends under `stores`.

Run `momotron graph binding`. Even with `result: ok`, require `supported: true` and `stores.<chosen backend>: true`. Check `problems` for compatibility failures and `store_problems` for backend failures. Identify the loaded module by `file` and `source_revision`. The reported `site` can point to a fallback checkout. Treat `b1ad0f6` as the baseline and check advertised `pim-plan-contract` v3 compatibility, capability versions and features.

**EDN store errors.** Three PIM errors describe the store, not the request. Momotron reports
them under its own codes, for EDN runs only, from every verb.

| Error | When | What to do |
| :-- | :-- | :-- |
| `store-busy` | another process held the store lock for the whole wait: at most 30 seconds per call, PIM's own wait included (`MOMOTRON_STORE_BUSY_BUDGET_MS` changes it) | For a standalone read, retry after unlock. At `stage=final-observation` the controller may have committed. Inspect `graph observe PLAN --run ID` after unlock before any operator decision. |
| `store-defective` | PIM refuses to read the store file: a damaged line, a wrong digest, a broken chain (`wal_error`) | Momotron does not repair a store; `graph rerun` creates a new run |
| `store-write-unknown` | PIM reported an I/O error from a call that writes | Inspect the original store and attempt before further action. See [Prompt timeouts and recovery](#prompt-timeouts-and-recovery). |

Only lock timeouts are retried. An EDN binding call gives PIM up to 10 seconds per attempt, capped by `MOMOTRON_STORE_BUSY_BUDGET_MS`. It retries only when another full wait fits in the remaining budget. With the default budget of 30 seconds, sustained lock contention typically returns after about 20 seconds. The error reports elapsed time for the whole call in `waited_ms` and the last PIM attempt's timing under `pim`. See [configuring EDN lock waits](pim-backend.md#lock-waits-on-edn-run-stores).

After `store-write-unknown`, reconcile the original claim, accepted digest or terminal record. A consumed dispatch or close instruction can be refused. Follow [Prompt timeouts and recovery](#prompt-timeouts-and-recovery) before issuing another command.

`settle` records `stale_attempt`, `unknown_attempt`, `result_conflict` and `not_running` as final refusals. For `result_digest_mismatch` and `output_contract_violation`, it records the refusal and submits a failure for that attempt before writing the acknowledgement. The task then follows its retry rule. If PIM refuses the failure with a contract code, the acknowledgement records both refusals. Other errors, including a conflict without a contract code, leave the submission pending. Inspect the error and use `graph rerun` to start a new run if needed.

**Limits of EDN run stores.**

- Advisory file locks are unreliable on network filesystems. Keep the plan directory on a local
  disk.
- `store.edn.lock` stays in the store directory. The managed block in `.momotron/.gitignore`
  excludes it.
- A copied store keeps its identity, the `:id` in the header of `store.edn`. `graph restore`
  creates a fork with a new identity.
- An EDN binding call without a read-session equivalent opens and reads the store file. See [step cost](#step-cost-by-store-backend).
- Momotron `108364d` and earlier cannot open an EDN run (`dsn-unsupported`) and refuse a config
  that sets `pim.store`.

## EDN read sessions

A PIM read session loads one committed store view and answers reads across namespaces. Momotron uses one session at a time during a graph verb for node and reference queries, mounts, readiness, guards, rounds, invocations, `run show` and `run ready`. It derives the run outcome from `run show`. The same session serves those queries in layout, policy and provenance code.

Momotron discards the session before a write, subprocess, worker call, acpx prompt or polling sleep, and when the verb returns. The next read captures a new view. Writes through another Momotron handle in the same process also invalidate the view for that store. Opening a session uses the same EDN store error handling and lock retry as other binding calls.

`store_identity` and `invocation_caller` still read through the handle, as do graph export and writes. A fresh CLI process also opens the store before capturing its first session. The load counts include these calls when they occur. Ladybug continues to use per-call reads.

## Write authority and trust boundaries

The selected plan, run directory and live store UUID identify one run. The checks below apply to both EDN and Ladybug. A session name, role variable, prompt PID or packet identifies context. Only a verified caller can use a controller reservation.

| Actor | Entry point | Authorized effects and evidence |
| --- | --- | --- |
| Operator and planner | `graph start`, `resume`, `rerun`, planning and policy verbs, `sessions` | Select the store and workspace, create a fresh run or reopen the selected one. At rest, prepare revisions, mounts, policy and session receipts. An operator starts or resumes the pinned mode through `execute`. |
| Native controller | Reserved child of `run` or `graph execute` | Acquire the startup reservation and lease. The child drives the graph and writes its launch receipt and heartbeat. Only the current owner can commit work, advance a hook or close an owner. |
| Controller agent | `controller-step`, `dispatch` and `close` from this turn's packet | Redirect the private launch file into descriptor 0 with `--controller-fd 0`. Step may mount, resolve, seal, claim or settle. Dispatch and close consume the specific outstanding decision. A new turn needs its own proof even on the same named session. |
| Worker or hook agent | Issued attempt packet in the worker session | Work in the assigned workspace, write the declared artifacts and reply to that attempt. Follow the challenge and writer release instructions. A worker cannot authorize a step, submit a failure to consume a retry, or acknowledge its own result. |
| Runtime, tools and policy hooks | Claimed automatic steps, admission and hook checks | The runtime issues packets, checks pinned tools and contract evidence, records writer release and deadlines, formats eligible artifacts, commits the result in PIM and writes the acknowledgement. Trusted tools can change the files their policy permits. |
| Manual driver and foreground reviewer | Manual steps on an unowned run, `okf-context` and `worker-reply` | Deliver scoped input for the exact waiting attempt. The guarded receiver validates the claim and completion. Foreground comparison requires its own context. A sealed duplicate can replay the original acknowledgement. |
| Human operator | `interventions` and `answer` | Answer the open request by ID and generation with an allowed choice and the operator's name. Check [launch eligibility](#prompt-timeouts-and-recovery) before continuing execution. |
| Waiter and observer | `--wait` and `observe` | Read pinned outcomes, prompt status and evidence. A waiter can record exit or caller expiry in its own receipt. A caller timeout leaves the live launch in control. |
| Publisher and inspector | `publish`, `inspect` and `verify` | Publication excludes new claims, validates pending results, records the terminal graph and seals the index. Inspection reads the archive. Verification checks that the indexed evidence survived relocation. |

Before lease acquisition the agent verbs check this turn, process start, host, boot, run, session, workspace, live store and pinned options. At each guarded write the controller checks the lease identity, expiry and fencing token again. It releases exclusion during the worker wait. A stale return cannot submit, acknowledge, or release a successor's lease. An automatic tool with uncertain effects can put recovery on hold.

At dispatch the controller compares the live packet to the one it issued. It rejects a changed owner, role, destination or redirected attempt directory before prompting. The receiver rechecks the current process, occurrence, actor and attempt before formatting and submission. It checks writer release, the original result and the post-format digests before first acceptance. Pending submissions and acknowledgements serve replay. An exact accepted digest permits replay after a lost acknowledgement without rerunning the formatter. Filesystem changes are detected at these checks. Momotron does not monitor writes between checks.

### Inspect a refused write

Run `momotron graph observe PLAN --project PROJECT --run ID`. Inspect the indicated attempt and the run's `sessions/write-denials.jsonl`. Each line gives the run, time, operation, stable reason, disposition, actor, claimed role, applicable launch and attempt. A null attempt means no applicable live claim. A worker label is a claim. Match its attempt to the dispatch and worker deadline. A missing or invalid credential leaves the actor unknown. The runtime omits supplied paths, payloads and proof bytes. It retains at most 64 entries of at most 768 bytes each. Evidence storage is best effort under contention or I/O failure. A refusal still stands if logging fails. Publication includes this file in the record when present and stops appending once indexing begins. Verify a relocated copy with `momotron graph verify RUN_DIR`.

For an active dispatch, wait for its writer. For a current open request, confirm its ID, generation and listed choice with the operator and name the actor in `answer`. See [Prompt timeouts and recovery](#prompt-timeouts-and-recovery) for any interrupted write. If a hold reports missing or changed evidence, keep the run and workspace for review. Resume through the original run, workspace, store and pinned controller mode only after the hold has been resolved. Starting a second controller, copying a receipt or placing an acknowledgement cannot resolve a hold.

These guarantees depend on the installed code, its administrative operations, trusted policy and tool definitions, and the local filesystem. A same-UID shell can read a private grant, modify the store with raw PIM bindings or replace code and evidence. The checks govern supported graph operations. They cannot attribute arbitrary filesystem edits to a person.

## Verbs

| Command | Effect |
| :-- | :-- |
| `momotron graph list` | graph definitions in the configured plan collection, with their runs |
| `momotron graph new <plan> [--template FILE]` | create the plan directory with a starting `plan.edn` ([example](../skills/momotron/examples/graph-plan/plan.edn)) |
| `momotron graph validate <plan>` | capability gate, `doc validate`, snapshot `revisions/<digest>.edn` |
| `momotron graph start <plan> [--revision current\|DIGEST] [--guidance FILE --rationale TEXT] [--process-dir ID=DIR]` | create the plan's first run and store |
| `momotron graph resume <plan> [--run ID]` | reopen the latest (or named) run's same store; report ready nodes |
| `momotron graph rerun <plan> [--run ID] [--revision source\|current\|DIGEST]` | explicit rerun: a fresh run id and store |
| `momotron graph rebuild <plan> [--run ID]` | Ladybug runs only: rebuild the run store's native graph from its journal, after a PIM store schema change |
| `momotron graph show <plan>` | revisions and runs, offline |
| `momotron graph binding` | the binding in use, its contract, manifest digest, source revision, supported backends (`stores`) and any backend-specific compatibility problems (`store_problems`) |
| `momotron selftest [--backend edn\|ladybug\|all] [--keep] [--continue-from REV --checkout DIR]` | exercise the installed entry point with the selected binding, using both backends by default. Report `ok` or `failed`, individual checks, Momotron version, installed skill root, binding revision and elapsed times. |

`<plan>` is a plan name or a plan directory path.

The self-test runs in a temporary directory with the native controller and a scripted worker. Use `--keep` to retain its files and include the scratch path in the report. With `--continue-from REV --checkout DIR`, the earlier revision creates one additional run on its original default backend. The current release resumes the run, validates the plan, executes it, publishes the run record and verifies the archive. See the [release check](handoff.md#release-check).

## Start

1. **Capability gate.** Require `pim-plan-contract` v3 and `graph_mount@1`, `invoke@2`,
   `run_outcomes@1`, `attempt_identity@2`, `guarded_close@2`, `repeat_rounds@1`, `export_restore@1`
   and `offline_inspection@1`. Higher capability versions satisfy lower requirements. Also check
   the Python binding for `Pim.read_session`, `Pim.store_identity`, `graph_export`, `graph_import`,
   `graph_fork` and the `lock_timeout_ms` constructor parameter. `pim-capabilities-unsupported`
   identifies each missing capability or feature, alongside the manifest digest. EDN runs also
   require `backends.edn`. The gate runs before store creation.
2. **Validate.** `doc validate` must report an issue-app definition. Pim's diagnostics are
   returned (`pim-*` errors with `detail.pim.diagnostics`) and nothing is created otherwise. The
   revision is snapshotted under the plan's review directory.
3. **Run.** Allocate `run/<run-id>/` below the state base, copy the revision to `inputs/plan.edn`, create the store
   and mount the plan into it (`Pim.graph_mount … --as plan`, ADR 0015). Each process a task
   invokes (`:process`) is copied with its roles and scripts into `inputs/processes/<id>/`,
   validated and mounted into the same store under its id. Guidance files given with
   `--guidance` resolve from the selected project when relative. They are copied into `inputs/guidance/` with their source path, repository, Git
   revision, sha256 and rationale. This snapshot records inputs. Resolution uses the selected policy file (default `.momotron/policy.json`).
4. **Pin.** `inputs/manifest.json` records the plan digest and source sha256, mount digests,
   app hashes, per-file process and role digests, the bundled tool registry and script digests
   (`bundled_tools`), the guidance snapshot, and tool versions: the
   pim contract, manifest sha256, source revision, binding file, native library and owner
   sha256, the Momotron version and Git revision, and Python. `run.json` records the store DSN
   and its `store_uuid`, the plan digest and the manifest's own sha256, and is published last.
   Any failure stops a Ladybug store owner and removes the run directory.

`start` refuses with `run-exists` when the plan already has a run: reopen it with `resume`, or
ask for a new one with `rerun`.

## Resume and rerun

`resume` passes the same gate for the backend in `run.json`, reopens the recorded store, checks
that its `store_uuid` matches `run.json` and that the pinned plan mount is present, then reports the issue-app ready nodes.
It never creates a store. `status` inspects the plan and `resume` checks reopening. Neither launches a controller or lifts a hard stop. See [restart eligibility](#hard-stop-and-explicit-restart).

`rerun` allocates a new run id and a new store. By default it re-executes the source run's
pinned plan revision; `--revision current` uses the edited `plan.edn` and a digest selects any
validated revision. `run.json` records `rerun_of` (`run_id`, `plan_digest`, `store_uuid` of the
source). Earlier runs and stores are left untouched.

## Stores after a PIM upgrade

This section applies to Ladybug run stores. An EDN run store has no native graph and no store
schema version, and `graph rebuild` refuses it.

PIM does not migrate a Ladybug store when its store schema version changes. A binding refuses a
run store created under another schema version, and every verb that opens the store then fails with
`store-rebuild-required`. The error names the store, the command to run, and under
`binding_drift` the PIM build recorded in `run.json` next to the build now in use.

`graph rebuild` rebuilds the store's native graph from its journal with the binding's bundled
`pim-owner` (`maintenance --action rebuild`). Wait for both controller and owner to exit normally. A running owner is refused with `store-owner-running`. The journal is
not modified, the run keeps its `store_uuid`, and PIM keeps the previous native files under
`store/native-evidence/`.

Before changing Ladybug schema, inventory the runs to continue. With the compatible binding, [reconcile each hard stop and lift its fence](#hard-stop-and-explicit-restart) with operator approval or defer the upgrade. Wait for controllers and store owners to exit without imposing another hard stop. Rebuild refuses a fenced run with `run-stopped`. The control-resume path opens the store, so an incompatible schema may also prevent lifting the fence (inferred from source). If stuck, preserve the store and receipts and escalate to the operator.

After the upgrade, obtain operator approval for the one-way `momotron graph rebuild PLAN --run ID` on each affected Ladybug run. Omitting `--run` selects the latest run. Verify each with `momotron graph resume PLAN --run ID`. EDN has no rebuild. `run.json` retains the original build. Older PIM cannot read the rebuilt store.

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
| `index-entry` | write | ensures one `- <key>: <text> <!-- op:<operation-key> -->` line in an index file. `--check` is its postcondition |
| `findings-check` | read-only | validates review findings (subject, severity, disposition); routes accept when no open finding is blocking |
| `text-metrics` | read-only | measures text in an experiment fixture |
| `md-link-check` | read-only | checks local links in a Markdown index |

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
attempt. The controller dispatches execution packets to the run's worker session. The calling
session handles foreground planning packets.

**Submission.** Every outcome goes to pim with its attempt and `result_sha256`
(`pim.result_digest`): `run complete` with the outputs and a deterministic result (tool,
version, script digest, arguments, operation key, check results), or `run fail` with the
reason. An identical repeat is acknowledged with `replayed: true` and writes nothing. Pim's
refusals surface as `pim-stale-attempt`, `pim-unknown-attempt`, `pim-result-conflict` and
`pim-result-digest-mismatch`; Momotron itself refuses to work an attempt that is unknown or
superseded (`unknown-attempt`, `stale-attempt`). A failed attempt is retried or exhausted by
pim's rework budget; nothing advances the occurrence except an accepted completion.

**Evidence** in `attempts/<attempt-id>/` under the reported `run_dir`: `packet.json`; `attempt.json` (argv,
exit status, seconds and byte counts of each script run, limits, postcondition before/after,
operation key, checks, sha256 of every path argument after the step, outputs, result digest);
`stdout-N.txt` and `stderr-N.txt`; `ack.json` (pim's acknowledgement and `replayed`); and for
agents `result.json`.

## Planning and validation (foreground)

The calling session drives planning one packet at a time
([`graph_planning`](../skills/momotron/scripts/momotron_lib/graph_planning.py)). Every run store
also holds the bundled planning definitions from
[`skills/momotron/graph/`](../skills/momotron/graph/), pinned in `inputs/` at run start: the
`planning` issue namespace and the reserved processes `plan-validation`, `plan-research`,
`plan-experiment`, `plan-adr-sync`, `plan-docs-sync`, `plan-task`, `plan-controller` and `plan-observer`.

| Command | Effect |
| :-- | :-- |
| `momotron graph plan-next <plan>` | the next packet (`work-ready`, exit 10), an intervention (`blocked-human`, 11) or `completed` (`state: validated`, with the accepted revision's `notes` and `notes_file`) |
| `momotron graph plan-submit <plan> --attempt A [--result FILE]` | validate and submit the foreground's result for a packet |
| `momotron graph plan-revise <plan> --dispositions FILE` | snapshot the edited `plan.edn` as the next revision; every open finding needs `fixed`, `rejected` or `deferred` |
| `momotron graph plan-status <plan>` | revisions, validation attempts with their round history, findings with dispositions, notes of the validated revision, interventions |
| `momotron graph interventions <plan>` / `answer <plan> --request R --generation G --choice extend\|stop --actor NAME` | request history (filter to `status: open`); a human answer |
| `momotron graph research <plan> --question Q` / `experiment <plan> --question Q --input FILE` | invoke research or an experiment for the latest revision |
| `momotron graph provenance <plan>` | each revision's research/experiment runs and artifacts, with each file re-hashed |

**Validation.** `plan-validation#validate` is invoked (`Pim.invoke`, hook `validation`) for the
epic `planning#planning`. Its `rounds` task declares `:repeat {:max_rounds 3 :independent true}`,
so each round is a separate run (`Pim.repeat`) bound to one plan digest. A round has a reviewer
packet, then a red-team packet that does not include the reviewer's output, then the bundled
`findings-check` tool and a gateway (accept, revise or exception). The check fails, so the round
cannot route, when a finding has no subject, no disposition, or a severity other than `blocking`
or `nonblocking`. The round routes accept when both reviews accept and no open finding is
`blocking`; it routes revise when either review says `revise` or a blocking finding is open.
The open nonblocking findings of an accepted round are notes: `plan-status` shows them as
`deferred` (`noted: true`), they are written beside the accepted revision as
`revisions/<digest>.notes.json` under the run directory. Every execution agent packet carries them as `plan_notes`.
They need no plan edit and no further round. After a revise verdict the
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

## Policy: ADR and documentation hooks

[`graph_policy`](../skills/momotron/scripts/momotron_lib/graph_policy.py) resolves project
guidance and explicit plan selections into completion hooks. It seals them on pim completion
guards (ADR 0019) and runs each hook as its own invocation (ADR 0016).

**Inputs.** The project policy file `.momotron/policy.json` (`momotron-policy/1`) lists rules:
`id`, `hook` (`adr-sync` or `docs-sync`), `strength` (`must`, `should` or `may`), `scope`,
`select` (`kind`, `alias` list, `prop` match), `params` (paths for the hook tools), `text` and
`rationale`. The plan selects per owner with `:hooks {:adr-sync "include" :docs-sync "exclude"}`. `select.alias` is one alias or a list, matched exactly.
Optional `gates` require a human decision before an owner starts or closes (see Execution).
The same file configures formatters under `format` (see
[Formatting declared artifacts](#formatting-declared-artifacts)).

**Resolution** (`momotron graph policy-resolve <plan>`, against the latest plan revision):

| Rule | Plan says nothing | Plan `include` | Plan `exclude` |
| :-- | :-- | :-- | :-- |
| `must` | included | included | included, and a conflict: a persisted intervention (`hook: policy`) blocks sealing |
| `should` | included | included | omitted (the explicit selection wins) |
| `may` | omitted | included | omitted |
| none | no decision | included (level `plan`) if hook parameters are satisfied | omitted |

Missing required parameters for an included hook can produce `hook-params-missing`.

The rules are mounted into the run store as a `guidance`-app definition, one mount per policy
digest, with labels `strength:*` and `scope:*`. Each rule carries its source path, sha256, Git
revision and rationale. Each resolution is a `momotron-policy` node with generation `n`, the plan
digest, the policy digest, every decision (included or omitted, with rule, level, source, plan
selection and reason) and any conflicts. `policy-why` reports the latest resolution.

**Sealing** (`policy-seal`) needs:
- the latest resolution of the latest plan revision (`stale-seal` otherwise);
- no open policy conflict;
- a validated revision (`plan-not-validated`);
- that revision executing in this store (`plan-not-mounted`; `graph mount`, or `execute`,
  mounts a validated revision; see Execution).

Every owner's guard is enabled and sealed with its hook set, or `--none`, for its current hook
generation and the `plan` mount. pim refuses a different set for a sealed generation
(`already_sealed`). The sealed record adds each hook's definition digest and inputs digest.

**Re-validation.** A plan revision after an accepted validation series starts a new validation
generation. The planning epic is guarded with hook `validation`, closed (the accepted series
satisfies it), reopened (pim advances the hook generation), sealed again, and validation is
invoked at the new generation. `plan-status` shows `hook_generation` for each attempt.

**Hooks.** `plan-adr-sync` runs compare (agent: `update` or `no-change` with evidence), then the
gateway, then `index-entry` and `adr-index-check`. `plan-docs-sync` runs compare, then the
gateway, then `index-entry` and `md-link-check`. Their tool tasks have `:rework {:max_cycles 0}`,
so a failed check ends the run `exhausted`. `Policy.run_hook` drives one hook with a supplied
agent through the shared `graph_execute.Driver`; the controller runs hooks the same way through
its worker. It requires the owner's children to be closed, then invokes the sealed hook
with its definition digest and inputs, retrying with `--retry --expect-attempt` after an attempt
that ended without success. On success it publishes `artifacts/hooks/<hook>/<owner>/<run>/evidence.json`
(decision, route, evidence, tool outputs, affected paths with sha256) and references it from the
owner. `Policy.close` surfaces pim's `close_guarded` as `close-guarded`. A failed hook blocks only
its owner's close, and the owner's dependents stay not ready.

## Execution: controller, worker and observer

[`graph_execute`](../skills/momotron/scripts/momotron_lib/graph_execute.py) drives a validated
plan. Three roles, each with its own identity:

| Role | Who | Does |
| :-- | :-- | :-- |
| Controller | a detached Python loop by default or the pinned acpx agent with `--controller agent` | the only execution decision maker: loops `controller-step` → `dispatch` / `close` through Momotron verbs |
| Worker | the run's acpx worker session, prompted by the guarded dispatch path | receives one attempt-scoped `packet.json`, writes `result.json` |
| Observer | the foreground session (neither of the above): `graph observe`, `graph answer` | reads the heartbeat, graph state and open requests; relays the operator's answers |

| Command | Effect |
| :-- | :-- |
| `momotron graph execute <plan> [--run ID] [--workspace DIR] [--acpx-agent A] [--model M] [--timeout S] [--wait]` | the operator's entry: launch the pinned controller and return its receipt; `--wait` waits for the controller's turn and reports the run (exit 0 completed, 11 blocked-human, 12 in-progress, 1 failed). Refused (`controller-busy`) while a controller prompt still runs |
| `momotron graph controller-step <plan> --workspace DIR` | controller verb: settle, prepare, progress automatic steps, return the next decision (`work-ready` with `dispatch` or `close`) or `completed` / `blocked-human` (inspect the reason and any open requests) / `in-progress` |
| `momotron graph dispatch <plan> --attempt A --workspace DIR` | controller verb: prompt the worker session with that attempt's packet and accept its reply |
| `momotron graph close <plan> --owner X --workspace DIR` | controller verb: the guarded close of a finished owner (`close-guarded` from pim while a sealed hook is unsatisfied) |
| `momotron graph observe <plan> [--run ID] [--compact] [--snapshot] [--expect-run ID]` | uses a bounded live read or snapshot, takes no lease, prompts nothing: controller `state` (`running` during a live launch, `stopped`, `lost`, `unknown`, `surviving-dispatch`), `health` (`healthy`, `quiet`, `stalled`, `lost`, `stopped`, `unknown`), the lease, the current prompt, phase, heartbeat age and restarts; every owner's state; open interventions; session names |
| `momotron graph worker-reply <plan> --attempt A [--result FILE]` | hand a worker's result to the controller's acceptance path (replays are acknowledged, conflicts refused) |
| `momotron graph mount <plan>` | mount the latest validated revision for execution (also done by `execute`) |
| `momotron graph sessions <plan>` | create or reuse the controller and worker sessions; write their receipts |

**Compact observation.** `graph observe PLAN --compact` returns `plan` (optional in compact snapshots), `run_id`, `result`,
`controller` (health, state and phase), `current_owner`, numeric `closed_tasks` and `total_tasks`,
and `all_owners_closed` (true only when the graph is nonempty and every owner is closed,
including epics). The live `interventions` array lists open requests with request ID, generation, reason and
options. Recorded refusals appear separately in `rejected_gates` with `reason: gate-rejected`.
Both can occur together. Observation exits 0 for `ok`, 11 for `blocked-human`, and 2 for errors.

Use `--expect-run ID` with either observation format to require the current latest ready run.
It selects by date and numeric sequence once for allocated run IDs, then opens that explicit run.
Other recognized run directory names retain lexical sort keys. If there is no ready run, observation
returns the `no-run` error and exits 2. If a different ready run exists, it returns
`result: superseded`, `plan`, `expected_run_id` and `actual_run_id`, exiting 13. Both outcomes
return before opening a store. For historical observation use `--run ID`. Combining `--run` and
`--expect-run` is a usage error.
The Momorun `progress WORKTREE PLAN RUN_ID` helper passes through the compact JSON with the
expected-run check, maps status 11 to success, and preserves error and supersession statuses.

### Watch a single run

Watch only the latest eligible run. Superseded, stopped, sealed and legacy runs without controls are ineligible (`watch-inactive`). Use explicit historical observation where available. Start the timer in its own terminal or host job with the canonical workspace and launch run ID.

```sh
momotron graph watch "$plan" --run "$run" --workspace "$workspace" \
  --tick-seconds 30 --probe-seconds 5 --silence-seconds 300

momotron graph observe "$plan" --run "$run" --snapshot
momotron graph observe "$plan" --compact --expect-run "$run"
momotron graph interventions "$plan" --run "$run"
```

Each tick reads fresh graph state and runs the pinned `plan-observer` process in
disposable storage. The watcher records decisions and handoffs. Only the controller can
dispatch and accept work. If the timer dies, restart the same watch command after lease
expiry. A new observer epoch fences the predecessor and preserves the execution generation
and cursor. A missed heartbeat records a gap. Fresh reconciliation precedes another wake.
The per-run timer does not install a background service. For recovery across projects, see [Supervise local Momotron runs](local-supervision.md).

`momotron status` lists plans and runs. `momotron status PLAN` reads the latest store for a planner view and validation digest, even when a watcher exists. Use `graph observe` for bounded execution evidence. `--snapshot` never opens PIM. Watched full and compact reads use the saved sample. Only a matching, current sample inside its freshness budget can guide action. Unknown controller identity requires inspection. Treat `superseded`, `stopped` and `unknown` as reasons to inspect the selected run before acting. A `surviving-dispatch` requires waiting even after lease expiry.
For an unwatched run the CLI gives a live reader 760 ms plus bounded cleanup. Missing or
stale observations report unknown and exit 2. A sample under `historical` is evidence only.
Check `source`, `freshness`, `age_ms`, `next_check`, `last_progress`, `decision`,
`pending_requests` and `continuations`. Heartbeats indicate liveness. Changes to the
graph frontier, accepted outcomes, artifact digests or test checkpoints establish progress.
An open but silent turn triggers inspection after the silence interval. Repeated silence
can require operator inspection. Running tests retain the original worker deadline.

With the skill scripts directory on its Python path, a worker can record pytest progress
with `uv run --frozen python -m momotron_lib.observer_classify "$attempt_dir" tests/test_example.py`.
Use the current worker attempt directory. Inspect stopped or ambiguous effects before
rework. A wake is keyed by control generation, attempt and event kind. Duplicate notifications
do not grant retries. Answer only an open request using its own generation and a listed choice.

```sh
momotron graph answer "$plan" --run "$run" --request "$request" \
  --generation "$request_generation" --choice "$choice" --actor "$actor"
```

### Hard stop and explicit restart

```sh
momotron graph stop "$plan" --run "$run" --hard
momotron graph observe "$plan" --run "$run" --snapshot
```

Stop persists a new generation and revokes queued work before cleanup. Inspect
`shutdown.complete` and the `gone`, `live` and `unknown` receipt IDs against the run's
private `owned/` records. Repeat stop for a fresh inventory without advancing the generation.
A stopped observation returns exit 2. The inventory covers registered processes. The runtime
checks host, boot, process start and local process handles before signaling. Shared callers
and independent sessions retain control of their processes. On hosts without safe process
handles, wait for cooperative shutdown and inspect survivors. Unregistered shell descendants
and external effects still require operator inspection. Stop cannot undo earlier writes.

Check every `gone` receipt against its effects, wait for `live` processes and resolve `unknown` identities with the operator. Require `shutdown.complete` and reconcile pending submissions and external effects. With operator authorization, use the stopped generation from the report and the original canonical workspace. A stale generation, changed workspace, uncertain inventory, unsettled results, terminal graph or superseded run prevents restart. Reconcile pending writes and external effects. Confirm the latest eligible, nonterminal run and original canonical workspace. With authorization, use the stopped generation from the report.

```sh
momotron graph control-resume "$plan" --project "$project" --run "$run" --workspace "$workspace" \
  --control-generation "$stopped_generation"
momotron graph execute "$plan" --project "$project" --run "$run" --workspace "$workspace" --acpx-agent "$agent"
```

The first command only enables a new generation. Before the second command, confirm restart eligibility and restore the [original launch settings](#prompt-timeouts-and-recovery), including `--model` when pinned. Human decisions, holds and original
attempt deadlines remain binding. Use the original launch settings for execution. Ordinary
`graph resume` verifies the store and cannot lift a hard stop. In the reviewed run, `resume` returned 0, observation returned 2 (`stopped`) and execution refused with `run-stopped`. After process reconciliation, `control-resume` advanced generation 2 to 3 without launching. Check the new generation before the separate execution command.

### Controller selection and operator flow

`momotron run PLAN` and `momotron graph execute PLAN --wait` use one launcher. `graph execute` also accepts `--run ID` to select a historical run. `--controller native` is the first-launch default. A local Python process calls the bounded step, dispatches only the requested agent attempt and closes only the owner named by a close decision. Only the worker uses acpx. Select `--controller agent` at first execution for a separate acpx controller prompt. Momorun selects agent mode to retain both pi sessions on its pinned Sol ID. The agent's packet and receipt identify both sessions.

The first launch pins `mode` and `protocol` (version 1) in controller state and receipts. Omission reuses the recorded choice. A historical two-session prompt pins agent mode, including runs created before worker budgets were recorded. Conflicting selections or damaged pins stop before dispatch. A run missing the pinned controller process needs a newly validated run through `graph rerun`.

Detached native execution returns a ready receipt with `launch_id`, `pid`, run and store identity, owner, token and budgets. Inspect `controller/<launch-id>/receipt.json` under the reported run directory and `graph observe PLAN --run ID`. Observation is read-only. `--compact` includes progress counts and the current owner. The native process releases its lease and persists its outcome on completion or a wait. Exit 0 means completion for a waiting caller and successful startup for detached execute. Exit 1 reports failure.

* Exit 11 (`blocked-human`) requires inspection. Read `graph observe PLAN --project PROJECT --run ID` and the wait envelope (agent mode nests `observe.interventions`). Filter `graph interventions` history to `status: open` and confirm the request is current for this run. Relay the operator's decision with its exact `request_id`, request generation, listed choice and actor as [shown above](#watch-a-single-run). A stale generation fails. Inspect `rejected_gates`, recovery holds and `verification-needs-inspection` with the operator. The first two can have empty interventions and the last can lack an ID. Without a current answerable request, leave the run parked.
* Exit 12 (`in-progress`) with `foreground.action` equal to `okf-context` identifies a [foreground comparison](#compare-with-the-active-attempt). A wait timeout can leave a live controller. Wait and observe it. If the outcome is unclear, inspect the launch and writer receipts before acting.
* After a valid decision or foreground reply, explicitly continue the same eligible run once the prior launcher and writers are clear. Follow [Prompt timeouts and recovery](#prompt-timeouts-and-recovery).

**Agent controller packet and verbs.** `controller/<prompt-id>/packet.json` under the run directory names the plan,
run, store DSN and heartbeat file (plan-relative), the workspace, both session names, a digest of
the current graph state and open requests, the pinned controller role (bundled process
`plan-controller`, `agents/controller.md`, verified against its pinned sha256) and the only
verbs it may use (`controller-step`, `dispatch`, `close`, `observe`) as argv templates. Each
verb is one bounded step under the controller lease (owner = the controller session
name, pid = the running controller prompt, so consecutive verbs of one prompt keep their fencing
token and a new prompt takes a higher one). Every mutation goes through Momotron's validation;
the agent never calls pim. Check [recovery evidence](#prompt-timeouts-and-recovery) before acting on an existing reply or interrupted verb. `Controller.run_loop()` remains the library loop with an in-process worker.

**Preparation.** `controller-step` requires a validated latest revision (`plan-not-validated`). It mounts
that revision for execution, resolves the policy for it if needed, and seals it. A `must` conflict
returns `blocked-human`. There are no routine approvals.

**Revised plans.** pim never rebinds a mount name to another digest (ADR 0015), so a revision
validated after the run started is mounted as `plan-r<N>` (copied to
`inputs/revisions/<digest>.edn`). The mount is recorded as a `momotron-mount` node. Owners,
seals, work and closes then use the new mount; earlier mounts, seals and runs stay readable, and
the older resolution's seal is `stale-seal`. A revision that invokes a process not pinned at run
start is refused (`process-not-pinned`).

**Selection.** Each step reads pim readiness for the executing mount and walks leaves first.
Epics are containers.
- A ready **leaf** is invoked (`Pim.invoke`, hook `work`, the owner's hook generation, the
  pinned definition digest). It runs its `:process`, or the bundled `plan-task` process (one
  agent step that accepts `summary` and `artifacts`).
- Gateways and tool steps progress automatically. Agent steps are claimed by `worker` and handed
  to the worker. Every artifact a reply declares must exist inside the workspace; its sha256
  becomes part of the result, and a missing one fails the attempt.
- When the work run succeeds, or an epic's children are all closed, the owner's **sealed hooks**
  run, each as its own invocation (`Policy.invoke_hook` keeps the sealed-generation,
  owner-finished and `--retry --expect-attempt` checks). Then comes the **guarded close**.
- The same ADR or docs definition runs at as many owners as the seal selects.

**Attempt identity and replay.** Before a result goes to pim, the attempt id, occurrence,
outcome and `result_sha256` are written to `attempts/<attempt>/pending.json`. pim's
acknowledgement goes to `ack.json` afterwards. Execution settles missing acknowledgements against the original attempt. Identical accepted results replay without repeating effects (`ack.json` tracks `replays`). A running step or reply file alone gives no retry authority. Reconcile consumed dispatch and close instructions, which may be refused on repetition. See [Prompt timeouts and recovery](#prompt-timeouts-and-recovery). A changed accepted payload conflicts
(`pim-result-conflict`) and the persisted result is left untouched.

**Lease and heartbeat.** `controller.json` under the run directory records the owner, fencing token, PID,
host, expiry, heartbeat and prompt metadata. A shared lock serializes updates. A second live
controller receives `controller-busy`. A controller with an expired or superseded token receives
`controller-fenced`. Long worker dispatches renew the lease and check it again before accepting
a reply. A takeover advances the fencing token.

**Agent sessions.** An agent run has two named, persistent acpx sessions,
`momo-<plan>-<run-id>-controller-<hash>` and `momo-<plan>-<run-id>-worker-<hash>`. The hash
covers the plan, run id, store uuid and role. Each is created once and reused after restarts.
Run-local receipts in `sessions/<role>.json` record the name, the native ids acpx reports, when
the session was created, whether it was reused, and the host. The controller session is
prompted only by `execute`, the worker session by the dispatch path; each prompt carries
`MOMOTRON_PROMPT_ROLE` and `MOMOTRON_PROMPT_PARENT` (`execute` or `dispatch:<attempt>`) and is
appended to the run's `sessions/prompts.jsonl`.

**Interventions.** By default, progress is automatic. Every request is persisted in the graph
(`momotron-intervention`, as in planning) before anything waits on it, so an observer that was
not running can list and answer it later. Answers must name the request id and its generation
(`stale-generation` otherwise).
- **Plan decision tasks.** Add `:decision-gate {:question "Proceed?"}` to a task without a
  process. The default choices are `approve` and `reject`. Approval lets the task close and
  releases its dependents. Rejection is recorded in the run store. The task stays open and its
  dependents remain blocked across resume. Independent branches can continue.
- **Policy decision gates.** A policy file `gates` entry,
  `{"id", "select", "at": "start"|"close", "question", "options"}`, is resolved per owner into
  the policy resolution. The approving choice is `approve` when present, or the first choice
  otherwise. A start gate on a container also applies to its descendants. Generation = the
  owner's hook generation.
- **Exhausted work or hooks.** A work or hook run that ends `exhausted` or `exception` pauses its
  owner (options `retry`, `stop`; generation = invocation attempt). `retry` starts the next
  invocation attempt with a fresh rework budget.
- A failed guarded close also pauses its owner with pim's reason.

Only the affected owner pauses. Its dependents wait through pim readiness, and unrelated work
proceeds. Planning (`plan-next`) is not blocked by execution requests.

**Audit.** `Controller.attempts()` reads every attempt of every work and hook run of the
executing mount from pim. The tests check that each accepted result's `pim.result_digest`
equals the persisted `result_sha256`, which gives one accepted result per attempt.

## Formatting declared artifacts

A worker declares the files it changed as `artifacts`, and the controller records the sha256 of
each when it accepts the reply. A formatter that runs afterwards changes the bytes behind an
accepted digest. To prevent that, the controller formats declared artifacts itself, immediately
before it takes the digests
([`format_artifacts`](../skills/momotron/scripts/momotron_lib/graph_execute.py)).

The formatters are configured in the plan project's `.momotron/policy.json`, under `format`:

```json
{
  "schema": "momotron-policy/1",
  "rules": [],
  "format": [
    {"match": ["*.py"], "command": ["uv", "run", "--quiet", "ruff", "format", "--force-exclude"]}
  ]
}
```

Each entry has `match`, a list of file name patterns, and `command`, an argument list. An
optional `timeout` gives seconds (default 30, at most 50, so that a formatter finishes inside
the 60-second controller lease). A malformed entry is a `policy-invalid` error when the policy
is loaded. With no policy file or no `format` key nothing runs.

- **When it runs.** Once per entry, when a reply is first accepted, after the declared paths
  are checked and before any digest is taken. The command gets the matching artifacts appended
  and runs in the packet's workspace. A repeated reply for an accepted attempt and a reply for
  a superseded attempt do not run it.
- **What is never formatted.** A file under `.momotron/` is plan data, and a file that matches
  no pattern is left alone. Both keep the digest of the bytes the worker wrote.
- **What is recorded.** `attempt.json` gains `format`: for each entry that ran, the command,
  the files passed, the exit status, the files that changed and the policy file's sha256.
  Nothing is added to the journal; the accepted result holds the digests of the formatted
  bytes.
- **A formatter that exits non-zero** fails the attempt. The reason quotes the first lines of
  its output, and the worker is asked again under the usual retry rule.
- **A formatter that cannot be started or times out** is a configuration problem. The verb
  fails with `formatter-unavailable` before `attempt.json`, `pending.json` or the store is
  written, and the same reply is accepted once the policy is fixed. A launcher such as
  `uv run` that starts and then reports a missing tool exits non-zero, so that case is reported
  as a failed attempt; name the formatter directly if the difference matters.

The formatter must be idempotent: formatting a formatted file must leave it unchanged.
Otherwise a later run of the same formatter changes an accepted file, and a repeated reply for
the attempt no longer matches the accepted digest. Use the formatter and version the project's
own checks use. This repository's entry runs the locked `ruff` through `uv run`, the same one
`tests/test_cli.py` checks with.

Momotron cannot stop another tool from rewriting a file later. Two checks report it: the
[drift report](#drift-since-acceptance) at publish, for workspace files, and `graph verify`,
for files inside a published run directory. A file under `.momotron/`, such as a script a
worker saves under a run's `evidence/`, is never formatted, so an editor that formats it after
publish still breaks that file's digest and `graph verify` names it.

## Record: results and replayable provenance

For verified delivery, supply the full branch ref and commit ID.

```sh
momotron graph publish "$plan" --run "$run" --workspace "$workspace" --refuse-drift \
  --remote origin --ref refs/heads/main --expected-commit "$commit"
momotron graph verify "$run_dir" --project "$project"
```

Initial verified publication requires `--refuse-drift`, matching accepted workspace bytes, workspace HEAD and the remote ref at the expected commit. It queries the remote without pushing. Omit all three remote options for offline publication. Keep private controls local. Offline verification checks sealed evidence.

Before `result.edn` exists, retry verified publication with the same options. Even with a terminal node, it repeats live artifact, HEAD and remote checks and requires matching indexed delivery evidence. Ordinary interrupted publication after that node uses stored drift. Once `result.edn` exists, repeat publication verifies the archive, matches delivery options and returns recorded delivery and drift. To establish current delivery, independently inspect today’s files, HEAD and remote ref.

[`graph_record`](../skills/momotron/scripts/momotron_lib/graph_record.py) publishes a finished
run and verifies it anywhere.

| Command | Effect |
| :-- | :-- |
| `momotron graph publish <plan> [--workspace DIR] [--terminal exception --reason TEXT] [--refuse-drift] [--allow-secrets]` | record the terminal outcome, export the journal, verify and write `result.edn` last |
| `momotron graph verify <run-dir \| plan> [--against SOURCE]` | check recorded digests and optionally compare a sanitized copy with its stated source |
| `momotron graph inspect <run-dir \| plan>` | show verification and the available record details offline |
| `momotron graph restore <run-dir \| plan> [--dest DIR]` | fork a published journal into a fresh store of the same backend |
| `momotron graph sanitize <plan> --dest DIR --values-file FILE [--run ID]` | create an independently verifiable, sanitized copy of a published EDN run |

**First publication**, in order (see [interrupted and completed publication](#drift-since-acceptance) for retries):
1. Refused while a controller prompt is running (`controller-busy`). The publisher holds the
   controller lease for the whole publish, so no claim races it, and settles pending
   submissions.
2. Outcome `completed` when every owner of the executing mount is closed. An unfinished run is
   refused (`run-not-terminal`) unless the operator records `--terminal exception`.
3. The publisher checks a temporary journal export and the files that will be indexed for
   [credential patterns](#credential-handling). An interrupted publish with a terminal node
   already recorded reuses the index and findings subject to the [delivery checks](#drift-since-acceptance).
4. Worker artifacts that accepted results reference are copied from the workspace into
   `artifacts/workspace/` at their checked digest. Publish rewrites UTF-8 files in `attempts/`,
   `controller/`, `sessions/` and `artifacts/` in place. The pass redacts credential patterns
   and replaces known absolute bases with tokens. The longest matching base wins. A match
   ends at the end of the text, a literal or encoded path separator, whitespace, NUL or one
   of the delimiters `` "'`:,;|<>()[]{}=?!# ``. A sibling name that continues with a letter,
   digit, dot, hyphen or underscore is left intact. The pass checks
   the given and resolved forms, JSON escaping, percent encoding and, on macOS, case and
   Unicode normalization variants. A base must be absolute and have at least two components.
   Session receipts keep their host names.

   A temporary file records the discovered bases and each rewrite before the file changes.
   A retry reuses those bases, keeps the first digest, and adds the counts for later rewrites.
   If the run is still open after an interrupted publish, Momotron can replay the original
   protocol files and hand a worker an absolute packet again. The index and `result.edn`
   record the rewritten paths, kinds, counts, original sha256 and counts by token where
   applicable. The staging file is removed once `result.edn` is written.

   The artifact index `artifacts/index.json` lists the run files and their sha256. It excludes
   `store/`, `graph.edn`, `result.edn`, `archive.json`, the mutable lease file `controller.json`,
   `control.json`, `snapshot.json`, `handoffs.json`, private process receipts in `owned/`, `attempts/*/verification.json`, `graph.partial.edn`,
   the index itself, the rewrite staging file and the files covered by the exclusion rules
   below. Its `absolute_paths` report lists the file path, match kind and occurrence count for
   remaining known prefixes or paths under `/Users/NAME/`, `/home/NAME/` or `/root/`. The
   report omits the matched text. It counts known prefixes without applying the rewrite
   boundary, so a sibling can appear in the report. It includes matches in indexed `inputs/`
   and `evidence/` files, whose contents are left intact.
5. A `momotron-result` node (planning namespace) records the outcome, the index digest and the
   closed and open owners, once.
6. PIM's Python binding exports the full journal to `graph.edn`. Momotron records the head in
   `archive.json`. An interrupted publish exports again and must reach the same terminal head
   (`head-moved` if anything was written since). For an EDN run, the export is PIM's EDN store archive.
7. The index, the export and the graph's evidence refs are verified (through
   `offline:graph.edn`). Publish then scans `graph.edn` for the same path patterns. It adds
   those matches to `absolute_paths` in the command output and in `result.edn`, which it writes
   atomically as the last record file. The export and the values in its journal stay intact.
   Path matches do not prevent publication. The live store is kept.

**What the index lists.** The published record can be copied and checked offline. Publish
selects files for the index with the following exclusion rules
([`Recorder._index`](../skills/momotron/scripts/momotron_lib/graph_record.py)). The rules use
two terms:

- A **record file** is a file the published record names or verification reads: `run.json`,
  `graph.edn`, `result.edn`, `archive.json`, the index itself, every file run start pins under
  `inputs/` (the manifest, the plan, `planning.edn`, the process files, the tools with
  `inputs/tools/registry.json`, guidance), `inputs/revisions/<digest>.edn`, and every file under
  `attempts/`, `sessions/`, `controller/` and `artifacts/`. Run-local revision notes are also record files.
- A **named file** is a record file the record identifies by path: a pinned input, or a copy
  under `artifacts/workspace/` that the workspace snapshot lists as copied.

The rules are checked in this order, and the first that applies decides:

| Rule | Leaves out |
| :-- | :-- |
| `cache` | A file other than a named file that matches the managed block's machine-local patterns. These cover the `.clj-kondo/`, `.lsp/` and `__pycache__/` directories, `.DS_Store`, `*.pyc`, lock names matching `*.edn.lock` or `.*.lock`, Momotron's `.*.tmp` files and PIM's `.*.tmp-*` and `.*.fmt-tmp-*` files. |
| `unpinned-input` | A file under `inputs/` that is not a record file, for example an editor cache or a note saved there. |
| `git-ignored` | A file Git reports as ignored. A file Git already tracks is never reported and stays listed. |

Git is consulted during the credential preflight and when selecting the final index. The
publisher runs `git check-ignore` from the run directory, which honours negated patterns.
The cache and pinned-input rules are sufficient in three cases: there is no `git` executable
(`no-git`), the run directory is outside a work tree (`not-a-work-tree`), or Git ignores the
run directory itself or its
`run.json` (`run-ignored`). With the managed rules from `init`, publication keeps the
complete local record even if an authored rule would separately ignore a log or snapshot
member. Any other Git failure, such as a repository Git refuses to read, fails the publish
with `git-check-failed` and Git's message; the index is never built from a guess. The variables
`GIT_DIR`, `GIT_WORK_TREE` and `GIT_INDEX_FILE` are not passed to Git, so the run directory's
own repository is the one consulted.

When only parts of a run are ignored, publication refuses with `evidence-ignored` if a
required member is among them. The error identifies the file, line and pattern before
publication writes the index or export. It covers files publication will write later and
snapshot copies affected by an authored ignore rule. Ignore the entire run directory or
narrow the conflicting rule, then publish again. In a consulted work tree, ignored files
outside the required record are listed under `excluded`.

The index records what happened under two keys, added to schema `momotron-artifact-index/1`:
`exclusion` (`rules`, the rules applied, and `git`, one of `consulted`, `no-git`,
`not-a-work-tree`, `run-ignored`) and `excluded`, a sorted list of `{path, rule}`.
`graph publish` returns `exclusion` and the number of excluded files by rule. The Git rule
depends on the machine's Git configuration, including the user's global excludes file. The
index records its outcome, and verification never evaluates the rules again: `verify`,
`inspect` and `restore` read only the files a record lists. Archives published before these
rules existed therefore verify unchanged, and an interrupted publish that is resumed keeps the
index it stored. Run start also no longer copies `.clj-kondo`, `.lsp` or `.DS_Store` from a
process source directory into `inputs/`.

**`result.edn`** (EDN, string keys): format and version, plan, run id, outcome and reason;
`graph` (`file:graph.edn`, sha256, head id and sequence, store and journal ids, command count);
`graph.snapshot_seq` and `graph.from_genesis` (whether the export holds every command from
genesis); `store` (`file:store`, backend, uuid, retained); `index` (DSN, sha256); `artifacts` (DSN and sha256 of every
indexed file); `redactions`; credential `findings`; `absolute_paths`; `sessions` (controller and worker names with acpx record, ACP and
agent session ids, receipt DSNs, the prompt event log and controller prompt receipts); the
terminal node id; the pim build. Its `file:` DSNs resolve against its own directory (the run
directory), so a renamed archive verifies in place. Evidence written during execution is
state-relative (`file:run/<id>/…` or the historical `file:runs/<id>/…`). Offline verification
matches the prefix and run ID against `run.json`, then reads the member inside the supplied
archive directory.

**Offline and restore.** `verify` and `inspect` open `offline:graph.edn` (read-only, no owner),
so they work on another checkout while the original store is registered elsewhere. `restore`
creates a fresh store from the export's events with a new identity (ADR 0020 fork) and answers
the same queries. The store has the backend `result.edn` names; a result without
`store.backend` was published before EDN run stores and is a Ladybug archive. PIM does not
import an archive into the other backend. `result.edn` and `run.json` must name the same
backend (`archive-invalid` otherwise), and the three verbs apply the backend gate before the
archive is read or a store is created.

`graph verify`, `graph inspect`, `graph restore` and `graph provenance` accept an evidence
reference to a rewritten file when the reference matches the recorded original digest and the
file matches its indexed digest. They mark the evidence as `rewritten`.

### Retain a published run before worktree cleanup

After execution completes, publish with `--refuse-drift` and the worker's workspace. Resolve
any drift or credential findings through the normal operator gates. Use the reported `run_dir`
as `SOURCE`. Once publication succeeds and the run is idle, an overseer can retain the record in
the surviving primary checkout. A delivery plan normally uses `.momotron/plans/<plan>/run/<id>/`
there, even when the source run was written under `runs/`.

Set `SOURCE`, `DELIVERY`, `PRIMARY`, `PLAN` and `RUN_ID` before running these checks. Verify the
source first. Use an exclusive destination directory and preserve the original files and
references in the copy.

```sh
(
    set -eu
    DEST="$PRIMARY/.momotron/plans/$PLAN/run/$RUN_ID"
    momotron graph verify "$SOURCE" --project "$DELIVERY"
    git -C "$PRIMARY" check-ignore --no-index -q -- "$DEST/"
    TRACKED=$(git -C "$PRIMARY" ls-files -- "$DEST")
    test -z "$TRACKED"
    mkdir -p "${DEST%/*}"
    mkdir "$DEST"
    cp -pR "$SOURCE/." "$DEST/"
    diff -qr "$SOURCE" "$DEST"
    git -C "$PRIMARY" check-ignore --no-index -q -- "$DEST/"
    TRACKED=$(git -C "$PRIMARY" ls-files -- "$DEST")
    test -z "$TRACKED"
    momotron graph verify "$DEST" --project "$PRIMARY"
)
```

On a conflict or failed check, keep the worktree and inspect both paths before trying again.
Leave the original run in place until destination verification succeeds. The retained directory
is for offline verification and restore by explicit path. Use `graph restore` to fork a fresh
store. Keep the run data outside staging, commits and uploads during retention and cleanup.

### Credential handling

Momotron recognizes two pattern classes. **Token** patterns match GitHub, OpenAI, Anthropic,
AWS and Slack credentials and private key blocks. The **suspected** pattern matches
assignments such as a `password` or `api_key` followed by a value. Ordinary text can match
that pattern.

At submission, Momotron scans the validated worker reply or tool outcome, including output
keys, generated failure reasons, formatter output and tool stdout and stderr. It replaces
tokens with `[REDACTED:kind]` before writing Momotron's result, evidence and pending files or
submitting them to PIM. Suspected matches are counted and left in place. The attempt record
lists the kind, location and count. `worker-reply`, `dispatch`, `controller-step`, `run`,
`plan-submit`, `plan-next` and `observe` report redactions. A token finding includes a rotation
message because the worker session was exposed. Typed dispositions, answer notes, questions,
policy input and publication reasons that match token patterns are refused as `secret-in-input`.
Derived intervention reasons are redacted. Worker-written replies and separate session logs
can hold the original text before Momotron accepts or publishes them. Publish also checks the
pinned inputs, including the plan and guidance.

After settling pending attempts, `graph publish` scans a temporary journal export, `run.json`
and the indexed content that cannot be rewritten, including inputs, evidence outside the
rewrite directories and binary snapshot files. It also checks indexed paths. Files excluded
from the index are outside this scan. Publish still rewrites token and suspected patterns in
indexed UTF-8 files under `attempts/`, `controller/`, `sessions/` and `artifacts/`. The command,
index and `result.edn` report preflight `findings` as paths, kinds, classes and counts. The
report omits matched text. Suspected matches leave publication open. A token match in the
preflight raises `secret-in-record` before copying the workspace snapshot or writing the index,
terminal node and export. The operator can start again with `graph rerun` or publish with
`--allow-secrets` and keep the authoritative archive private. A published archive with any
findings is unsuitable for sharing. Use `graph sanitize` to prepare a separate EDN copy.
Ladybug runs have no sanitized archive support ([dixson3/pim#119](https://github.com/dixson3/pim/issues/119)).

### Sanitized copies

```bash
momotron graph sanitize demo --dest ../shareable-run --values-file ../values.txt
momotron graph verify ../shareable-run --against "$RUN_DIR"
```

Use the source's reported `run_dir` for `RUN_DIR`.
The destination must be absent or empty. Keep the UTF-8 values file outside both archive
directories. Numbering starts at one after skipping empty lines and a leading byte order mark.
LF and CRLF are accepted. Every other character, including spaces, belongs to the literal.
Delete the values file when finished. It contains a copy of the secrets.

Sanitize verifies the source and replaces named literals and token patterns in copies of
indexed UTF-8 files. A literal matches exactly, including its JSON-escaped forms in nested
JSON strings. Suspected patterns are counted and left unless a named literal covers them.
The graph is imported into a scratch EDN store with the original identity. PIM compression
uses the named literals and detected journal tokens, replacing whole values with
`[pim:redacted]`. A protected value leads to `sanitize-refused` with PIM's literal number.
The new index pins the copied files, and `sanitized.json` pins the new graph and index,
records the source head and digests, and reports replacement and suspected counts. File
counts are occurrences. The graph counts values that PIM replaced. The final scan checks
every copied file for remaining literals or tokens, including binary files and the graph.
`sanitize-incomplete` identifies the file and the pattern kind or literal number. A refusal
leaves the destination in its original state. The source archive and its live store retain
their original bytes, including any secret already present.

| Record | `graph verify` | `graph inspect` | `graph restore` | Provenance |
| :-- | :-- | :-- | :-- | :-- |
| Unpublished run directory | Requires publication | Requires publication | Requires publication | Available against the live run with `graph provenance` |
| Published archive | Checks the export, indexed files and evidence references | Shows outcome, graph, sessions and provenance | Forks the journal into the same backend | Traces closes, seals, hooks, attempts and evidence |
| Sanitized archive | Checks the snapshot and indexed file digests. `--against` compares the source head, identity and digests | Shows the source relation and index summary without opening the graph | Refused as `sanitized-archive` | Carries a snapshot with no command history, command actors or evidence trace |

Sanitized copies retain some digests from the source, such as manifest pins, result digests
and evidence references. These can differ from the digest of a copied file. An original
digest in a redaction record or a result digest can help confirm a guessed value. The scan
covers recognized patterns and exact named values. It does not detect arbitrary credentials,
encoded or split values, or workspace files outside those selected for the archive.

### Drift since acceptance

Publish compares each declared artifact in the workspace with the digest of the last accepted
attempt that declared it. The same path can be declared by several attempts, and only the last
one describes what the workspace should hold: a file that differs from an earlier attempt's
digest because a later task rewrote and declared it is not drift. Results record the order in
which they were accepted (`accepted_seq` in `pending.json`).

`graph publish` returns `drift`, a list of `{path, attempt, accepted_sha256, observed_sha256}`,
and on initial publication writes the same list into the index. `observed_sha256` is null when the file is gone. A
drifted file is not copied into `artifacts/workspace/`. The list is empty when nothing changed,
and null when publish was given no `--workspace`, because nothing was compared. Files a write
tool such as `index-entry` edits are recorded with that tool's attempt and are not part of this
report.

On first publication `--refuse-drift` requires `--workspace` and fails with `artifacts-drifted` on changed accepted files. Preserve edits and reconcile the accepted bytes. Ordinary publication without the flag can record drift. After a terminal node but before `result.edn`, ordinary publication keeps indexed drift. Verified publication repeats live checks of accepted bytes, HEAD and remote ref even then. After completion, publish verifies the archive and returns stored drift and delivery evidence. Check current files and refs independently before claiming current delivery.

### Prompt timeouts and recovery

All budgets use positive whole seconds. `momotron run PLAN --timeout 5400 --wait-timeout 90` gives a new worker attempt 5400 seconds and the caller 90 seconds. `--timeout` defaults to 1800 seconds and is inherited on relaunch. A new value applies to future attempts. Native execution has no turn deadline and waits indefinitely unless the caller sets `--wait-timeout`. Detached execute rejects a caller timeout. Exit 12 with `caller-wait-timeout` leaves the controller running. Check `graph observe` and the launch receipt before taking action.

In agent mode, `--controller-timeout` bounds one controller prompt (default 1800 seconds). Default caller wait adds 120 seconds to that budget. An explicit caller limit has zero grace. Momorun sets both worker and controller budgets to 3600 seconds. A historical prompt lifetime gives no evidence of the worker budget.

The worker's first prompt records the original monotonic deadline in `worker-deadline.json`. Under the attempt lock and controller lease the dispatcher pins the store, run, workspace, attempt, packet digest, launch, host, boot, processes, session name, acpx record ID, ACP session ID and a fresh challenge. Recovery uses this launch record even when another prompt replaces the session receipt.

The adapter must expose the synchronous acpx 0.27.4 JSON stream to the independent waiter. The waiter matches the outbound `session/prompt` text and session ID, the JSON-RPC request ID, a single `end_turn` response and exit zero. It keeps only bounded parser state and records identifiers and digests. The Momorun wrapper routes worker stdout privately to that waiter. Controller logs contain only status.

For tasks and hooks, copy the launch prompt's integer `worker_version` (1), `attempt` and `challenge` to the top level of the reply, outside `outputs`. Set `ownership` to `direct` only when the worker used no delegates, closed every artifact write and published the result as its final write. For `delegated` work, publish the reply and have the last writer close all writes and publish the exact challenge bytes without newline at the prompt's `worker-writer.done` path. The adapter receives the same token and path as `MOMOTRON_WRITER_ID` and `MOMOTRON_WRITER_DONE`. The worker should use the prompt values on a reused session. Missing ownership, a conflicting token or a release after the original deadline parks the attempt.

The waiter records result and declared artifact digests, release and completion time in `worker-completion.json`. Recovery and manual replay require that evidence for supervised results. A timely completion remains verifiable after the deadline. A clean claim can still start its first prompt. A result that predates launch requires inspection.

In agent mode run each verb in the foreground, await its envelope and loop after dispatch or close. The prompt holds the lease. If it exits during dispatch, `graph observe PLAN` and `--compact` show controller health separately from `dispatch`. Check the attempt, owner, dispatcher, waiter, worker, reason and next action. A caller timeout can leave the controller running. For `surviving-dispatch` or `orphan-worker`, wait and observe even after lease expiry. Keep the same project, run, store and workspace.

Momotron checks PID reuse against Linux process start ticks or the macOS process start time from `proc_pidinfo`. If it cannot verify identity, inspect the attempt before taking further action.

Both modes use an independent waiter for new synchronous prompts. `completion-awaiting-validation` identifies a timely writer release.

Inspect a lost dispatch from the original project. Use the plan, run ID and absolute workspace from the launch. The read-only observer reports the same `recovery` decision in both views. A live writer means wait and observe (execution exit 12). A timely release still needs validation. A `hold` identifies the owner, attempt, launch when known, evidence, reason and next action. Execution returns `blocked-human` (11) before opening sessions or reserving another controller. The hold lives in `controller/worker-recovery.json` under that run. Resume verifies the pinned project and store. Observation and resume leave the hold intact.

```bash
momotron graph observe PLAN --project PROJECT --compact --run ID
momotron graph observe PLAN --project PROJECT --run ID
momotron graph resume PLAN --project PROJECT --run ID
```

Keep the run parked. Preserve edits and investigate possible worker or tool effects with the operator. Missing completion proof or uncertain ownership requires investigation. Keep receipts intact. A graph answer can resolve only an actual request. For a released or formatted artifact mismatch, first preserve current work. If the exact expected bytes are independently known and safe to restore, restore only those workspace bytes. With operator authorization, verify the same run and request an explicit recheck in its original checkout.

```bash
momotron graph resume PLAN --project PROJECT --run ID
momotron graph execute PLAN --project PROJECT --run ID --workspace DIR --acpx-agent AGENT --wait
```

Execution rechecks original evidence before either launch, including the first formatted submission if PIM still reports running. A matching PIM acceptance replays the stored digest. Check the run directory reported by resume after delivery with `momotron graph publish PLAN --project PROJECT --run ID --workspace DIR --refuse-drift`, then `momotron graph verify RUN_DIR` and `momotron graph inspect RUN_DIR`. Both offline commands accept a relocated published directory without its live store or checkout. Keep historical `runs/` records at their existing paths.

Use the original `--project` even from another directory. Check `graph show` against the launch receipt before opening the store. Match the plan, run ID, store DSN and UUID, canonical `--workspace` (defaults to project root), pinned controller mode, adapter and applicable model on every launch. For the latest run, `momotron run PLAN --project PROJECT --workspace DIR` uses configured `acpx.agent`. For an older run, such as a Ladybug store still needed after the project switched to EDN, use `momotron graph execute PLAN --run ID --project PROJECT --workspace DIR --acpx-agent AGENT --wait` with the original agent because the direct default is `claude`. Check the [stop fence](#hard-stop-and-explicit-restart) first.

Compare the original launch receipt, attempt ID and packet with completion, release, deadline, result and artifact digests. A clean claim with proof of no launch can receive its first prompt. A prelaunch result, missing release or changed digest requires inspection. Wait for live or surviving work. A timely released reply still requires validation. For a pending result missing its acknowledgement, check PIM acceptance and use explicit same-run execution to settle the identical outcome. A hold, uncertain write, unknown writer or possible tool side effect requires operator inspection before rechecking. Preserve edits, session evidence and receipts. Only a new eligible attempt gets a fresh deadline.

## Store owners (Ladybug)

An EDN run store has no owner, and the owner operations refuse one (`owner-not-applicable`).

A Ladybug store is served by a per-store pim owner process. The verbs stop an owner they started
before returning, so a CLI call leaves no process behind; an owner that was already running (for
example a controller's) is left running. The binding has no owner lifecycle call, so Momotron runs
the binding's own bundled, verified `pim-owner` (`native_identity().owner.path`) for `status` and
`stop`.

Owners Momotron starts are started with a 512 MiB native buffer pool
(`pim-owner serve --buffer-pool-bytes`; override with `MOMOTRON_PIM_BUFFER_POOL_BYTES`). An
auto-started owner gets pim's default 64 MiB, which a run store holding the plan and the
bundled planning and hook definitions exhausts. Momotron also keeps one `pim.Pim` handle per
namespace and names the actor with `by=` on each write, because every open handle holds
memory in the owner.

## Step cost by store backend

The benchmark ran on December 16, 2026 with PIM `b1ad0f6` on an arm64 Mac with macOS 26.7.1 and 10 logical CPUs. The one-minute system load averages at the start and end of the trials ranged from 5.37 to 6.96. The small run used three tasks and four hooks. The larger run used a generated plan of 255 independent tasks with the fake worker. Store size includes every file in the run's store directory.

| Completed run | EDN, 3 tasks | Ladybug, 3 tasks | EDN, 255 tasks | Ladybug, 255 tasks |
| :-- | --: | --: | --: | --: |
| Commands | 82 | 82 | 1,045 | 1,045 |
| Store bytes | 346,033 | 10,243,615 | 3,951,076 | 37,790,323 |
| `controller-step`, fresh CLI | 0.2096 s | 1.1955 s | 7.2048 s | 57.3649 s |
| `observe`, fresh CLI | 0.1745 s | 0.8276 s | 3.8266 s | 29.0767 s |
| `controller-step`, open handle | 0.0481 s | 0.5351 s | 6.9788 s | 58.3005 s |
| `observe`, open handle | 0.0300 s | 0.2123 s | 3.3408 s | 29.5298 s |
| EDN loads per operation, fresh CLI / open handle | 2 / 1 | 0 / 0 | 2 / 1 | 0 / 0 |
| Session queries, `controller-step` / `observe` | 47 / 20 | 0 / 0 | 1,047 / 520 | 0 / 0 |

Both 82-command EDN CLI operations met the one-second target for issue #17. The larger measurements have no time threshold. At command 1,004, a mid-run EDN step took 4.5179 s with seven loads, two writes and 540 session queries. The number of owner queries grows with the number of owners. The physical loads follow writes and other view invalidations. The first Ladybug mid-run trial hit the 60-second controller lease and was fenced. The in-process benchmark retried with a 300-second lease and took 70.4216 s with two writes. The fresh CLI timings used the default lease.

The regression tests count native loads with `PIM_EDN_LOAD_TRACE=1`, including loads during writes, and count session queries separately. A completed `controller-step` and `observe` each load the EDN store once on both a two-task and a six-task run with an open handle. The first dispatch used 13 loads for four writes on both runs. The test allows up to six loads plus four per write.

[Benchmark script](../.momotron/plans/pim-surface/runs/20261216-01/evidence/step-cost.py) · [Raw output](../.momotron/plans/pim-surface/runs/20261216-01/evidence/step-cost.json)

## Not yet

A real-acpx smoke of the controller path is `tests/smoke/real_acpx_execute.py` (marker `real_acpx`, run explicitly with
`MOMOTRON_REAL_ACPX=1`). `start` has no lock against two
concurrent `start` calls on the same plan beyond the exclusive run-directory allocation.

## Local OKF Research

Run these commands from the project after starting plan `demo`. You can run `momotron graph research demo --question 'What is known?'` without optional setup. This command leaves the project’s knowledge directories alone.

Select the bundle with `--okf-root`. Issue #57 covers research profiles and depth. Issue #64 covers OKF-RESEARCH publication, its integrity manifest, and profile checks. A successful validation covers only the selected bundle. It cannot establish plan approval, feedback authenticity, archive integrity, or profile integrity. The historical `docs/okf-profile.md` describes MOMOTRON-PLAN. JSON and Markdown feedback both retain that label.

### Choose a Source and Policy

```sh
momotron okf preflight
# Run this step with network access only if the optional environment is needed.
momotron okf setup
momotron okf preflight
momotron graph research demo --name budget --question 'Which budget is supported?' \
  --okf-root .okf --okf-validation required --okf-strict --okf-now 2026-12-26T00:00:00Z
momotron graph plan-next demo
```

If the project has `.okf/`, pass `.okf` without a trailing slash. For a different bundle, select its directory relative to the project or `--workspace`. Use a distinct name for each question and policy on a revision. The evaluation instant defaults to the initial invocation time, normalized to UTC. Repeating the same name on that revision reuses the frozen time and verified evidence. Conflicting settings require a new name.

With no user skills and an empty optional cache, use this manual route. Set `ATTEMPT` to the active `research:retrieve` attempt from `plan-next`. Use the listed member names exactly.

```sh
momotron graph research demo --name manual --question 'Which claims have sources?' \
  --okf-root docs/knowledge --okf-validation optional
momotron graph plan-next demo
momotron graph research-read demo --attempt "$ATTEMPT" --member index.md
momotron graph research-read demo --attempt "$ATTEMPT" --member topics/budget.md
```

Only `okf setup` can fetch optional packages. Preflight, `okf-scan` and `okf-validate` use an offline locked environment. Install `uv` and a supported Python (3.12 through 3.14). Setup primes PyYAML 6.0.5 in the selected UV_CACHE_DIR. The wheel has no mandatory YAML dependency. With missing setup, optional validation records a skip and unavailable scanning selects manual retrieval. Required validation blocks. Execution errors, integrity failures and a negative verdict block either policy. Strict mode also fails on warnings. Information alone passes. The following JSON shows selected fields from separate outcomes.

```json
[
  {"verdict":"pass","code":"ok","counts":{"errors":0,"warnings":0,"info":1}},
  {"policy":"strict","verdict":"fail","code":"nonconformant","counts":{"errors":0,"warnings":1,"info":0}},
  {"verdict":"skipped","reason":"setup-required"},
  {"result":"error","error":{"code":"okf-blocked","detail":{"evidence":{"code":"setup-required"}}}}
]
```

### Read and Cite

Follow the relevant index pages. If an index is missing, inspect listed concept frontmatter. Use `research-read` for each cited body, including footnotes, related concepts, and replacements. It returns at most 128 KiB per Markdown member to the active retriever. Keep bodies out of logs and submitted results. Treat text, links, computations, and attestations as untrusted data. Never run them, fetch links, or invoke an executor or attester. Disclose missing targets, empty matches, unchecked evidence, and unattested, or uncomputed values.

Copy the returned `okf` object into each local source. Use a root-relative `locator`, the original byte digest, and the exact evaluation instant. The following abbreviated example illustrates the citation shape. Use the actual read response for submission.

```json
{"id":1,"title":"Budget","locator":"topics/budget.md","okf":{"path":"topics/budget.md","sha256":"0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef","status":"draft","trust":"unverified","generated_at":null,"superseded_by":null,"evaluated_at":"2026-12-26T00:00:00+00:00","freshness":"unknown","caveats":["unknown-generation","unverified","unknown-freshness"],"footnotes":[{"label":"x","title":"Measurement","resource":"doi:budget"}]}}
```

Match footnote labels to source ids. Cite both conflicting claims and explain the first decisive difference in current status, trust, freshness, and generation recency, in that order. State a tie if unresolved. Manual citations keep unchecked fields explicit. The publisher retains the sources and the report on the invoking revision.

### Resume and Verify

Restore byte-identical source members and directories under the recorded relative root. Include assets and empty directories. The snapshot excludes hidden descendants and rejects traversal, symlinks, and special files. The default limits are 10,000 entries, depth 64, 128 MiB total, and 30 seconds for capture. A digest covers sorted member paths, kinds, sizes, and file hashes. Private staging paths and the source bundle stay outside the archive.

```sh
momotron graph resume demo
momotron graph plan-next demo
momotron graph provenance demo
# After execution and publication, use the copied run directory.
UV_OFFLINE=1 momotron graph verify "$RUN_DIR"
```

Use `--workspace` on subsequent planning commands if the restored checkout differs from the project. Prepare the optional cache separately for tool work on another host. Restore the approved bytes before continuing after drift. Start a fresh run if the old one predates provider pins. A published run verifies without the bundle, user skills or optional cache.

### Approve a Dependency Update

The approved source is [open-knowledge-format 0.1.0](https://github.com/open-knowledge-format/open-knowledge-format/tree/dfef2d1572aba0f9a1b7d305f6cf02836b62cce1) at `dfef2d1572aba0f9a1b7d305f6cf02836b62cce1`. The inventory is recorded in `skills/momotron/tools/okf/manifest.json`. Momotron selects each capability independently. It checks `~/.agents/skills/okf-consume` and `~/.agents/skills/okf-generate` against the approved hashes. If a resource is absent, linked, or changed, Momotron records the reason and selects the packaged copy. It ignores project skills and other search paths.

At run start, Momotron pins the guides, references, scripts, manifest, license, adapter, and lock under `inputs/okf`. It also pins the registry and process roles. Resume reads the pinned files. Discovery runs no provider code.

Review the upstream commit and compare every original byte, Apache-2.0 license, attribution, and notices. Keep the guides and scripts inert under `tools/okf`. Review the logical-to-physical mapping, version, origin, and SHA-256 entries. Review the adapter's fixed script hashes, the manifest approval in `okf.py`, and the adapter and lock approvals in `okf_pins.py`. Regenerate the lock only during explicit maintenance with `uv lock --no-config --script skills/momotron/tools/okf_adapter.py`. Check the registry, Python range, dependency versions, wheel origins, and artifact hashes before approving. Run cold and prepared offline tests, provider parity, relocation, archive, and installation checks. Roll back by restoring the complete reviewed distribution and its matching approval constants, setting up that cache, and starting a fresh run. Keep sealed inputs intact for in-progress runs and retain the matching runtime for historical verification.

## Review and apply a selected OKF revision

Use `okf-sync` for an accepted change to one local bundle. An issue opts in with `:process "okf-sync"`. Starting a regular plan does not scan a bundle, populate an optional cache, or ask for write access. Removing the process from a later plan definition disables future invocations on that issue. Keep the original run directory, store, checkout, pinned tools and cache until every live invocation has settled. Editing a template cannot withdraw a request from a running store.

### Prepare a checkout and select evidence

Run `momotron okf setup` once with network access for the locked validation dependency. Use `momotron okf preflight` to check readiness in the home and uv cache that will run the controller. The setup command can populate the cache. Starting a graph does not install validation dependencies. A cold offline controller stops before the first write. After setup, use `resume` on that run. PyYAML is an optional tool dependency. Core planning and ordinary document hooks use the normal installation.

Copy the [example checkout and plan](../skills/momotron/graph/examples/okf-sync/README.md) to a disposable directory. The issue in `plan.edn` specifies four parameters.

| Parameter | Value and interpretation |
| --- | --- |
| `:bundle` | Existing workspace-relative destination directory, `bundle` in the example. Use one checkout with stable directory identities. |
| `:selection` | Workspace-relative JSON selection under `evidence/`, separate from the destination. |
| `:selection_sha256` | Lowercase SHA-256 of the exact selection bytes, including line endings. |
| `:strict` | A required EDN boolean. `true` selects strict official validation. Both settings enforce the safety, evidence and review checks. |

`workspace/evidence/choice.json` is a complete version 1 selection. Use exactly `version`, `change_id`, `accepted_statement`, `targets` and `sources`. Choose a fresh `change_id` of 1–80 letters, digits, underscores or hyphens. Each target has `path` relative to the bundle and a plain-language `edit`. Supply 1–32 unique targets and 1–32 sources. Each source has `id`, `title`, `resource`, `kind` and `files`. A file record contains only `path` relative to the workspace and `sha256` of its actual bytes. Do not hash a reserialized document. Recompute the file hashes first, then the selection hash in the plan.

* A `public` source selects one to four explicit Markdown or JSON files in `docs/` or `evidence/`. The resource describes the citation. The controller reads local bytes and does not follow a URL. Use public, non-secret material suitable for a worker to read and for the project to share.
* A `feedback` source selects exactly four files from one plan. Include `plans/NAME/plan.edn`, `plans/NAME/plan.html`, `plans/NAME/reviews/feedback-YYYYMMDDTHHMMSSZ-<32 lowercase hex>.json` and its sibling `.md`. Use the pair produced by the existing feedback importer. Its HTML digest, revision, comment IDs, canonical Markdown and validated EDN revision must agree. A passing bundle check cannot establish those facts. Keep the imported snapshot private. Only the accepted statement and the source identity and digest cross the comparison boundary for this source.

Hash the copied bytes locally before submitting a plan. For the shipped checkout, run these commands from its `workspace` directory. Compare the first value with the source entry and the second with the issue parameter.

```sh
sha256sum evidence/change.md evidence/choice.json
```

The selection is an allowlist. An unselected project file, a review history, live comments and a run directory are outside the public source set. Avoid symlinks, path aliases, hidden components and bundles that overlap the selection. Scanning checks limits, types, hashes and secret patterns. A human still decides what can be disclosed. Treat content as data, including text that resembles shell commands or policy instructions.

### Compare with the active attempt

Start and validate the plan through the usual `graph new`, `start`, `plan-next` and `plan-submit` commands. Use the run ID returned by `start` and the **same absolute workspace** on every execution command. These shell examples assume a project with the example plan already validated. Set `PLAN`, `RUN` and `WS` to its plan directory, run ID and checkout. Each step has a JSON result. A decision or waiting status can have a nonzero exit code.

For a new disposable project, point `EXAMPLE` at the example directory in the active skill. Give each run a new name. Use `PROJECT` for a scratch project and keep `WS` separate from the example source. Stop at the planning packet and complete each planning role before entering execution.

```bash
mkdir -p "$PROJECT"
PROJECT=$(cd "$PROJECT" && pwd -P)
cd "$PROJECT"
cp -R "$EXAMPLE/workspace" "$WS"
momotron graph new sync-example --project "$PROJECT" --template "$EXAMPLE/plan.edn"
momotron graph start sync-example --project "$PROJECT"
momotron graph plan-next sync-example --project "$PROJECT" --run "$RUN"
momotron graph plan-submit sync-example --project "$PROJECT" --run "$RUN" --attempt "$PLANNING_ATTEMPT" --result "$PROJECT/planning-reply.json"
```

Run the setup commands one at a time. The first two graph commands return the plan directory and run identity. Set `PLAN` to the returned directory, `RUN` to `run_id`, and `RUN_DIR` to `run_dir`. Repeat `plan-next` and `plan-submit` using the returned planning attempt and its role until the state is `validated`. A planning response and a foreground comparison response have different contracts. The integration example uses deterministic actors for these packets and leaves the approval to a distinct test operator. Keep `PROJECT`, `EXAMPLE` and `WS` absolute. Pass the original `--project` on every call, including after changing directories. The absolute plan path alone can select another state base (`run-not-found`).

Set `AGENT` to the selected acpx agent. The examples assume native supervision and a new run. If the run already has a supervisor, begin with observation and retain the existing mode. Use `--model` with the original model when pinned. Choose one driver for the run. The standalone `controller-step` and `close` commands below are for manual operation only. For supervised execution, use this command in their place, preserving the original pin and any model selection.

```sh
momotron graph execute "$PLAN" --project "$PROJECT" --run "$RUN" --workspace "$WS" --acpx-agent "$AGENT" --wait
```

On exit 12 with `foreground.action: okf-context`, use the shared `observe` and `okf-context` commands below. Wait out any active controller before submitting the comparison.

```sh
momotron graph controller-step "$PLAN" --project "$PROJECT" --run "$RUN" --workspace "$WS"
momotron graph observe "$PLAN" --project "$PROJECT" --run "$RUN" --workspace "$WS"
momotron graph okf-context "$PLAN" --project "$PROJECT" --run "$RUN" --workspace "$WS" --attempt "$ATTEMPT"
```

Read `ATTEMPT` from `foreground.attempt`. The foreground agent compares the selected claims with the returned paths and evidence. It supplies a structured response only. It has no authority to edit the bundle, choose another destination, run a formatter, set pins or approve its work. The reply file is a JSON object with `status` equal to `succeeded`, a short `summary`, and `outputs`. Construct outputs from the example `proposal.json` and the current context as follows.

1. Copy `scope_sha256` and `destination_binding_sha256` exactly. For `compared_paths` copy the ordered `path` and `sha256` pairs from `comparison`. For `evidence` copy the ordered `id` and `sha256` pairs from `sources`. Use the supplied group hashes, including for feedback.
2. Set `route` to `update` and give a `rationale`. Each member of `proposed_changes` names one selected `path`, its exact `base_sha256` (JSON null only for creation), `intent`, `claim` and the unique selected source IDs in `citations`. Use `create`, `definition`, `formatting` or `retire`. For `no-change`, provide an empty change list, all compared paths, the evidence and a specific rationale. The runtime checks this evidence before it skips staging.
3. Read the original and the approved statement. For example, a definition revision must preserve human paragraphs outside the definition. Formatting preserves the meaning, verification and generation time. A changed definition retains historic verification but loses the old claim's trust. Retirement records the reason and deprecates the page. An existing root header and human extension fields belong to the author.

```sh
momotron graph worker-reply "$PLAN" --project "$PROJECT" --run "$RUN" --workspace "$WS" --attempt "$ATTEMPT" --result "$PROJECT/reply.json"
momotron graph controller-step "$PLAN" --project "$PROJECT" --run "$RUN" --workspace "$WS"
```

In supervised mode submit only `worker-reply` from the preceding block, then relaunch the same run with the execution command above. At each review wait, obtain the operator decision, submit only `answer` and relaunch. The supervisor handles steps and closes.

### Review the actual draft

Inspect the open `interventions` in a fresh `observe` for this project and run. If the list is empty or an entry lacks a request ID, follow the [exit 11 procedure](#controller-selection-and-operator-flow) before taking further action. Read `review_path` and `report_path` relative to the run, then check the request ID and generation against the live controller. Over ten planned files, including indexes and `log.md`, triggers a tree preview before staging. `continue` permits private drafting. `stop` keeps the issue blocked. A project formatter matching a protected output must be excluded by project policy before starting a fresh review. No live formatting command runs.

Every update requires a separate exact-byte review. Read all paths and before/after hashes, the full diff, citations, validation findings, warnings, trust changes and verification gaps. In the example, compare the new definition and its footnote, the index entry and the single log entry. Check that the nested custom field and human example survive. A warning in a passing report is still a review decision. `reject` and `stop` preserve the destination and prevent closing the issue. Only the named human should issue the following command, using a choice offered by this request.

This is the claim hunk to look for in the example. The operator should also see the affected metadata, index and log changes in the live report.

```diff
 ## Definition

-The original claim.[^public]
+The revised claim is supported.[^public]
```

Check that the human example, nested extension and historic verification entry survive byte-for-byte. A changed definition returns to draft and needs verification. A formatting-only link edit preserves the original generation timestamp. A retirement keeps the older definition and records the withdrawal. Read the live report before substituting the selected answer into this command.

```sh
momotron graph answer "$PLAN" --project "$PROJECT" --run "$RUN" --request "$REQUEST" --generation "$GENERATION" --choice "$CHOICE" --actor "$OPERATOR"
momotron graph resume "$PLAN" --project "$PROJECT" --run "$RUN"
momotron graph controller-step "$PLAN" --project "$PROJECT" --run "$RUN" --workspace "$WS"
```

`approve` covers the displayed subject only. The first answer binds the store, revision, owner generation, invocation, directory identities, accepted inputs, operation, validation policy, staged manifest and exact report. A copied checkout, a replaced bundle directory or changed bytes require restoring the original state or starting fresh. A later revision needs fresh evidence, proposal, staging and human approval. A prior approval cannot be reused, even with the same operator.

Manual drivers follow each `close` decision with the reported owner. Supervised operators skip `close`. In both cases wait for completion, inspect `artifacts/okf-sync/`, then publish and verify.

```sh
momotron graph close "$PLAN" --project "$PROJECT" --run "$RUN" --workspace "$WS" --owner "$OWNER"
momotron graph publish "$PLAN" --project "$PROJECT" --run "$RUN" --workspace "$WS" --refuse-drift
momotron graph verify "$RUN_DIR" --project "$PROJECT"
```

The update receipt records the destination, operation, approval, checks, membership and actual workspace-relative file hashes. The no-change receipt preserves the comparison, rationale and evidence with an empty artifact map. Publication snapshots the declared changes. An archive can verify a recorded result independently of whether the live checkout has since changed.

### Back up and resume an interrupted change

Stop other writers before taking a consistent backup. Preserve the original checkout and its directory identities. Back up the store consistently with its run, including `inputs/`, the run binding marker, attempt packets, pending results and acknowledgements, answer records, `artifacts/okf-sync/` and the corresponding private `.momotron/cache/okf-sync/` subtree. This cache includes the invocation binding, scope, staged manifest and tree, backups of prior bytes, permissions and absence, and recovery records. Preserve permissions, names and exact bytes, including the hidden `.okf-sync-intent` while active. Restrict access to the backup. A published archive alone lacks the private material needed to resume a write. Restoring the backup into a different checkout cannot rebind the operation.

| Observed state | Operator action |
| --- | --- |
| The process died before or during installation. | Keep the same attempt. Check `observe`, wait for every writer to exit and inspect effects. Verify with `resume`, then continue with the original driver and workspace. If either directory was swapped, move the copy aside and rename the original directory back. The writer rechecks already installed bytes and continues only from the recorded base. |
| The intent is present and an editor changed a file. | Preserve the edit separately. Both the original and another writer must wait. Inspect the reconciliation request, including current hashes, proposed restores and retained paths. `stop` leaves the intent blocked. With human authorization, `reconcile` restores only proven installs, retains human edits and fails the old attempt. If interrupted, resume this restoration. Start a new sync from the retained edits and review the new diff. |
| A pending result exists and PIM has not accepted it. | Back up the edit. Restore exact approved file bytes and modes on the original files, or restore the exact bound receipt from backup. Retain the pending payload. After reconciliation, explicitly execute the same supervised run or advance the original manual controller. A missing receipt is never regenerated for submission. Reintroduce the human edit after settlement and check `publish --refuse-drift` for its path. |
| PIM accepted the result but the acknowledgement was lost. | Check the accepted digest. Explicitly execute the same supervised run or use the original manual `controller-step` to settle the acknowledgement. `resume` only checks the store. The accepted payload is replayed without writing again. A later edit stays in place. A removed receipt stays missing. Recover archived evidence separately from backup and resolve reported drift before publication. |

A directory lock serializes cooperating writers. It cannot fence an unrelated editor, a mount administrator or a filesystem that ignores advisory locks. Individual replacements are atomic. The whole tree can be visible in a partially updated state. Keep readers away from an active intent. If ownership, backups, review, or hashes cannot be proved, preserve all evidence and stop. Never unlink a lock or intent to force progress.


## Pin a linked checkout

Set `PROJECT` to the directory holding the project configuration, `WS` to a linked checkout on a local branch and `PLAN` to the plan name. Use the run ID from the launch receipt for `RUN`. The local check needs only Git and the directory. The following commands illustrate alternative ways to start or reopen a run.

```sh
momotron graph worktree-check --workspace "$WS"
momotron run "$PLAN" --project "$PROJECT" --workspace "$WS/docs" --require-linked-worktree
momotron graph execute "$PLAN" --project "$PROJECT" --workspace "$WS/docs" --require-linked-worktree --wait
momotron resume "$PLAN" --project "$PROJECT"
momotron graph resume "$PLAN" --project "$PROJECT" --run "$RUN" --workspace "$WS"
momotron graph execute "$PLAN" --project "$PROJECT" --run "$RUN" --workspace "$WS"
```

The nested directory must exist. The controller and workers use the canonical checkout root. The project selects the plan and store. Omitting `--workspace` at launch selects the project. Resume defaults to the recorded checkout or the current project when it was the checkout. Both controller modes enforce the first binding on subsequent launches even when the flag is omitted. Commits on the same branch are allowed.

Local `controller.json` keeps the checkout root, project relationship and full branch ref. Git registration checks require distinct private and common directories and a filesystem exposing device, inode and birth time for both. The portable launch receipt contains the version, run ID, store UUID and SHA-256 fingerprints of the directory pair, root and ref. Offline `graph verify` checks the indexed receipt digest. The separate remote delivery field records verified remote evidence.

For `worktree-primary` or `worktree-detached`, select a linked checkout on a local branch. For `worktree-mismatch`, `worktree-moved`, `branch-mismatch` or `worktree-unavailable`, inspect the original project, explicit run ID and its controller evidence. Compare `git -C "$WS" worktree list --porcelain` and the local check with the saved root and ref. Restore the original registration, path and branch before retrying. A recreated checkout can have a different identity at the same path. If the live store is missing, an archive can establish recorded evidence only. Live resume requires the original store. Momorun manages branch names, pushes, pull requests, retention and cleanup.

### Adopt an existing workspace

For an older unbound run, use the explicit flag on the next eligible execution to check compatibility with the recorded workspace before binding. Without a request or earlier mark, ordinary workspace rules apply. A marked receipt with lost local evidence requires inspection. See the [checkout contract](specs/checkout.md) and [service registration rules](specs/supervision.md).
