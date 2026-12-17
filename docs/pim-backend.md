# PIM binding and EDN workspaces

Momotron graph execution uses the native PIM binding. The separate `momotron pim` command remains available for native EDN workspaces.

## Using an installed PIM release (supported)

Configure `pim.site` in `~/.config/momotron/config.json` or `.momotron/config.json`. Use the `pim-py/site` directory from the installed release.

```json
{"schema_version": 1, "pim": {"site": "/path/to/pim/release/pim-py/site"}}
```

`MOMOTRON_PIM_SITE` overrides the configured site. Momotron then considers an importable binding with the document API or the site under `MOMOTRON_PIM_CHECKOUT` or `pim.checkout`. Graph execution requires PIM revision `b1ad0f6` or later with `pim-plan-contract` v3 and the required capability versions and binding features. The binding handles graph operations, including export and restore, without a `pim` executable on PATH.

Run `momotron graph binding` to check the selected site, source revision, required capabilities and binding features. If it reports a missing feature or incompatible capability, install a supported native binding, point `pim.site` at its `pim-py/site` directory and run the check again. If the binding passes the graph checks and lacks only the EDN backend, set `pim.store` to `"ladybug"` for new runs.

## Run store backend

New runs keep their store in an EDN file, `runs/<run-id>/store/store.edn`, with no owner process. The binding's manifest must report `backends.edn` as writable with `runs` and `graph_export`. To start new runs on Ladybug, set `pim.store` as shown below.

```json
{"schema_version": 1, "pim": {"store": "ladybug"}}
```

A run keeps the backend it was created on. `momotron graph binding` lists the backends the binding supports under `stores`. See [run store backends](graph-runtime.md#run-store-backends) for the layout, the verbs that apply to each backend, the store errors and the limits.

## Lock waits on EDN run stores

Set `MOMOTRON_STORE_BUSY_BUDGET_MS` to change Momotron's EDN lock wait budget. Momotron passes the wait directly to the PIM binding, so a shorter `PIM_EDN_LOCK_TIMEOUT_MS` has no effect on these calls. See [EDN store errors](graph-runtime.md#run-store-backends) for how retries use the budget.

## Upgrading PIM

After changing the binding, run `momotron selftest` before continuing existing runs. Its report names the binding's source revision and shows the results for fresh EDN and Ladybug stores. See the [release check](handoff.md#release-check).

A PIM release that changes the Ladybug store schema version refuses Ladybug stores created by earlier releases. Run `momotron graph rebuild <plan>` for each Ladybug run to be continued. See [stores after a PIM upgrade](graph-runtime.md#stores-after-a-pim-upgrade). EDN run stores have no native graph to rebuild.

Momotron `108364d` and earlier cannot open an EDN run and refuse a config that sets `pim.store`. Do not go back to such a version while EDN runs are in progress.

## Building from a checkout

From the PIM checkout, run `uv run crates/pim-py/scripts/build_native.py --release`. Set `MOMOTRON_PIM_SITE` to the resulting `target/pim-py/site` directory. The Momotron test suite uses an installed binding or the sibling checkout. Set `MOMOTRON_PIM_REQUIRE=1` to require a binding during testing.

## Separate EDN workspace interface

Set `backend` to `pim` to use `momotron pim validate`, `init`, `run`, `next`, `submit`, `status`, `freeze`, `provenance` and `takeover`. Run `momotron pim --help` for arguments. Concurrent workspace workers use distinct claimants. `submit` validates ownership and rebuilds the worker result contract from PIM state. The [graph runtime guide](graph-runtime.md) describes the graph plan lifecycle.
