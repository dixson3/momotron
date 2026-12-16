# PIM binding and EDN workspaces

Momotron graph execution uses the native PIM binding. The separate `momotron pim` command remains available for native EDN workspaces.

## Using an installed PIM release (supported)

Configure `pim.site` in `~/.config/momotron/config.json` or `.momotron/config.json`. Use the `pim-py/site` directory from the installed release.

```json
{"schema_version": 1, "pim": {"site": "/path/to/pim/release/pim-py/site"}}
```

`MOMOTRON_PIM_SITE` overrides the configured site. Momotron then considers an importable binding with the document API or the site under `MOMOTRON_PIM_CHECKOUT` or `pim.checkout`. Graph execution requires PIM revision `b1ad0f6` or later with `pim-plan-contract` v3 and the required capability versions and binding features. `momotron graph binding` reports the selected binding, contract, manifest digest and compatibility.

## Run store backend

New runs keep their store in an EDN file, `runs/<run-id>/store/store.edn`, with no owner process. This needs a PIM release whose capability manifest reports `backends.edn` as writable with `runs` and `graph_export`, which arrived with `pim-plan-contract` 3 (PIM `acdfbbd`). With an earlier binding, or to keep new runs on Ladybug, set `pim.store`:

```json
{"schema_version": 1, "pim": {"store": "ladybug"}}
```

A run keeps the backend it was created on. `momotron graph binding` lists the backends the binding supports under `stores`. See [run store backends](graph-runtime.md#run-store-backends) for the layout, the verbs that apply to each backend, the store errors and the limits.

## Upgrading PIM

Install the `pim` CLI and the Python binding from the same PIM build. `graph publish` and `graph restore` use the CLI on `PATH` and refuse it with `pim-cli-mismatch` when its manifest digest differs from the binding's. Compare `pim --json capabilities` (`data.sha256`) with `manifest_sha256` from `momotron graph binding`.

A PIM release that changes the Ladybug store schema version refuses Ladybug stores created by earlier releases. Run `momotron graph rebuild <plan>` for each Ladybug run to be continued. See [stores after a PIM upgrade](graph-runtime.md#stores-after-a-pim-upgrade). EDN run stores have no native graph to rebuild.

Momotron `108364d` and earlier cannot open an EDN run and refuse a config that sets `pim.store`. Do not go back to such a version while EDN runs are in progress.

## Building from a checkout

From the PIM checkout, run `uv run crates/pim-py/scripts/build_native.py --release`. Set `MOMOTRON_PIM_SITE` to the resulting `target/pim-py/site` directory. The Momotron test suite uses an installed binding or the sibling checkout. Set `MOMOTRON_PIM_REQUIRE=1` to require a binding during testing.

## Separate EDN workspace interface

Set `backend` to `pim` to use `momotron pim validate`, `init`, `run`, `next`, `submit`, `status`, `freeze`, `provenance` and `takeover`. Run `momotron pim --help` for arguments. Concurrent workspace workers use distinct claimants. `submit` validates ownership and rebuilds the worker result contract from PIM state. The [graph runtime guide](graph-runtime.md) describes the graph plan lifecycle.
