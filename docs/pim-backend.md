# PIM binding and EDN workspaces

Momotron graph execution uses the native PIM binding. The separate `momotron pim` command remains available for native EDN workspaces.

## Using an installed PIM release (supported)

Configure `pim.site` in `~/.config/momotron/config.json` or `.momotron/config.json`. Use the `pim-py/site` directory from the installed release.

```json
{"schema_version": 1, "pim": {"site": "/path/to/pim/release/pim-py/site"}}
```

`MOMOTRON_PIM_SITE` overrides the configured site. Momotron then considers an importable binding with the document API or the site under `MOMOTRON_PIM_CHECKOUT` or `pim.checkout`. Graph execution requires compatibility with `pim-plan-contract` v3 and the required capability versions and binding features. The binding handles graph operations, including export and restore, without a `pim` executable on PATH.

Run `momotron graph binding`. Even with `result: ok`, require `supported: true` and `stores.<chosen backend>: true`. Check `problems` for compatibility failures and `store_problems` for backend failures. Identify the loaded module by `file` and `source_revision`. The reported `site` can point to a fallback checkout. Treat `b1ad0f6` as the baseline and check advertised `pim-plan-contract` v3 compatibility, capability versions and features.

## Run store backend

New runs keep their EDN store at `store/store.edn` under the reported `run_dir`, with no owner process. New directories use `run/<run-id>/` below the plan state base. A historical `runs/<run-id>/` store uses its existing DSN. The binding's manifest must report `backends.edn` as writable with `runs` and `graph_export`. To start new runs on Ladybug, set `pim.store` as shown below.

```json
{"schema_version": 1, "pim": {"store": "ladybug"}}
```

A run keeps the backend it was created on. Publish and verify a local archive before retiring a checkout. `graph restore` forks the archive with a fresh store identity. `momotron graph binding` lists the backends the binding supports under `stores`. See [run store backends](graph-runtime.md#run-store-backends) for the layout, the verbs that apply to each backend, the store errors and the limits.

## Lock waits on EDN run stores

Set `MOMOTRON_STORE_BUSY_BUDGET_MS` to change Momotron's EDN lock wait budget. Momotron passes the wait directly to the PIM binding, so a shorter `PIM_EDN_LOCK_TIMEOUT_MS` has no effect on these calls. See [EDN store errors](graph-runtime.md#run-store-backends) for how retries use the budget.

## Upgrading PIM

After changing the binding, run `momotron selftest` before continuing existing runs. Its report names the binding's source revision and shows the results for fresh EDN and Ladybug stores. See the [release check](handoff.md#release-check).

Before changing Ladybug schema, inventory the runs to continue. With the compatible binding, [reconcile each hard stop and lift its fence](graph-runtime.md#watch-a-single-run) with operator approval or defer the upgrade. Wait for controllers and store owners to exit without imposing another hard stop. Rebuild refuses a fenced run with `run-stopped`. The control-resume path opens the store, so an incompatible schema may also prevent lifting the fence (inferred from source). If stuck, preserve the store and receipts and escalate to the operator.

After the upgrade, obtain operator approval for the one-way `momotron graph rebuild PLAN --run ID` on each affected Ladybug run. Omitting `--run` selects the latest run. Verify each with `momotron graph resume PLAN --run ID`. EDN has no rebuild. See [stores after a PIM upgrade](graph-runtime.md#stores-after-a-pim-upgrade).

Momotron `108364d` and earlier cannot open an EDN run and refuse a config that sets `pim.store`. Do not go back to such a version while EDN runs are in progress.

## Building from a checkout

From the PIM checkout, run `uv run crates/pim-py/scripts/build_native.py --release`. Set `MOMOTRON_PIM_SITE` to the resulting `target/pim-py/site` directory. The Momotron test suite uses an installed binding or the sibling checkout. Set `MOMOTRON_PIM_REQUIRE=1` to require a binding during testing.

## Separate EDN workspace interface

Set `backend` to `pim` to use `momotron pim validate`, `init`, `run`, `next`, `submit`, `status`, `freeze`, `provenance` and `takeover`. Run `momotron pim --help` for arguments. Concurrent workspace workers use distinct claimants. `submit` validates ownership and rebuilds the worker result contract from PIM state. The [graph runtime guide](graph-runtime.md) describes the graph plan lifecycle.

### Retrying a process submission

If a `pim submit` reply is lost, submit the same worker result for the same attempt and claimant. Momotron saves the original check results and exact PIM submission in controller-owned `.settlements/` before sending it. PIM can acknowledge the latest settled attempt again, so a retry can return the original decision without running acceptance checks a second time. A changed result, a superseded attempt, or a claimant who no longer holds the work is refused. A historical attempt settled before Momotron began saving this record retains its previous stale-attempt behavior. In v1 document and frozen workspaces, Momotron also coordinates final process settlement and takeover with a step lock across its separate plan and process stores. Concurrent writes from direct native PIM clients that bypass Momotron's workspace coordination are unsupported.

### Workspace formats

`momotron pim init plan.edn --out work --set backend=pim` creates a version 1 workspace by default. Add `--shared-store` to create a version 2 workspace with atomic child invocation. Both formats support the same work, submission, status, takeover and provenance commands. The manifest `pim-workspace.json` selects the format when reopening an existing workspace. There is no in-place upgrade between versions.

| Schema | Durable state | Freeze |
| --- | --- | --- |
| `momotron-pim-workspace/1` | `plan.inst.edn` and `processes/<pid>.inst.edn` | `pim freeze` converts each document instance to its own Ladybug store (`plan.db`, `processes/<pid>.db`). |
| `momotron-pim-workspace/2` | `workspace.edn`, one native EDN store with plan and process definition namespaces and mounts recorded in the manifest | `pim freeze` returns `pim-gap`. Native conversion of the shared store is unsupported. |

Both formats retain the copied plan and process definitions, assets and `attempts/` artifacts. In version 2 the manifest also maps local definition aliases to the mounted node IDs. Distinct process definitions can share a process-app namespace and their mount and node IDs distinguish them. Configured process IDs with the same native mount digest share its mount, including equivalent definitions with explicit or implicit app hashes. Each step keeps its own invocation owner and its configured executor directory.

For version 1, `pim provenance` reads the invocation recorded in the plan step's properties and the process run's definition provenance. A crash or competing writer between run creation and recording the invocation can leave an orphan or abandoned run, which `pim status` reports. These records stay readable after freezing.

For version 2, Momotron calls native `Pim.invoke` with the mounted plan task's persistent node ID as owner, the plan mount, hook `process`, the owner's current generation (initially 1), and the step parameters. PIM commits the run and its invocation binding together and ensures the same child on replay. Separate plan steps have distinct owner IDs even when invoking the same process definition. `pim provenance` reconstructs the invocation from PIM's owner lookup and reports its binding and the child's pinned definition provenance. `pim status` scans the mounted process namespaces for orphan runs, listing each run once regardless of how many configured process IDs share a mount. For an unconfigured process, the orphan's `process` field gives its mounted process key.

An existing v2 invocation keeps the parameters recorded in its native binding. Momotron uses those parameters for worker packets, resumed attempts and acceptance checks. Editing the parent step's parameters after invocation does not change the existing child's inputs. Attempting to invoke the same key explicitly with changed parameters returns PIM's `invocation_drift` conflict.

Version 2 coordinates Momotron writers through the advisory `.momotron-workspace.lock` in the workspace. Under this lock, a writer compares the expected native store head, performs the write, and reads the new head. Starting a child rechecks the current step assignee under the same lock before invoking PIM. Takeover competes with other writers through this boundary. The lock is held only during coordination and native operations, with worker execution and acceptance checks outside it. Direct PIM clients do not take Momotron's workspace lock, so coordinate any external writes separately.
