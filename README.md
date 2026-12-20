# Momotron

Momotron plans, reviews and executes work as an EDN graph. Each run has a PIM store with pinned inputs, durable attempts and recorded human decisions. By default the store is one EDN file in the run directory; set `pim.store` to `"ladybug"` for a Ladybug store ([run store backends](docs/graph-runtime.md#run-store-backends)). For an overview of the lifecycle, see [How Momotron works](docs/how-momotron-works.md) or the [standalone HTML edition](docs/how-momotron-works.html).

[Compare Momotron with Gas City](docs/orchestration-roadmap.md) and follow the work on independent supervision, worker pools, operator handoff and shared Casefile storage.

## Install

Use uv-managed Python 3.12 or newer and install the native PIM binding separately. Momotron requires `pim-plan-contract` v3 and the capabilities and binding features checked by `momotron graph binding`. The binding handles publication and restore without a `pim` executable on PATH. See the [PIM installation guide](docs/pim-backend.md#using-an-installed-pim-release-supported) and [upgrade instructions](docs/pim-backend.md#upgrading-pim).

Install the skill from a checkout with `npx --yes --package=skills@1.8.1 skills add /path/to/momotron --skill momotron --agent claude-code --copy -y`. Add `--global` for user scope. Use the installed skill's `scripts/momotron.py` with `uv run`, or install a standalone CLI with `uv tool install --from /path/to/momotron momotron`.

For isolated milestone delivery with Astra reviewers, a Sol implementation worker and progress reports, install the [Momorun companion skill](skills/momorun/SKILL.md) alongside Momotron. Select both in the same command with `--skill momotron momorun`. Momorun adds a delivery workflow to the existing graph runtime.

Run `momotron selftest` to check the installed CLI and PIM binding on both backends.

## Quick start

```bash
momotron graph binding
momotron init
momotron new demo
momotron plan start demo --actor alice
momotron graph plan-next demo
momotron status demo
momotron run demo --workspace ../checkout
momotron resume demo
```

Edit the EDN plan under `.momotron/plans/demo/plan.edn`. Follow each planning packet and submit its result with `graph plan-submit`. Use `graph observe` to see controller state and interventions. An operator answers through `graph answer` using the request ID, generation and recorded choice. A rejected decision gate blocks downstream work. `resume` reopens the same store. `graph rerun` creates a fresh one.

## Review and publish

```bash
momotron render demo
momotron serve demo
momotron feedback import demo
momotron graph publish demo --workspace ../checkout
```

The HTML review page includes nodes, dependencies and run history. The loopback review server saves comments into the page. Feedback import writes snapshots under the plan's `reviews/` directory.

A `format` key in `.momotron/policy.json` names formatters that run on a worker's declared files before their digests are accepted. `graph publish` reports declared files that changed afterwards as `drift`.

If publication finds a credential, the operator decides whether to rerun or use `--allow-secrets` to publish a private record. For a published EDN run, `graph sanitize demo --dest ../shareable-run --values-file ../values.txt` creates a separate copy for sharing. See [credential handling](docs/graph-runtime.md#credential-handling).

After publish, commit the run directory under `.momotron/plans/<plan>/runs/` with the tracked files listed in the [run layout](docs/graph-runtime.md#layout). The rules written by `momotron init` exclude the live store, controller lease, partial export, locks and temporary files.

## Development

Use `uv sync` and `uv run pytest`. PIM-backed tests require an installed binding. See the [graph runtime guide](docs/graph-runtime.md) for CLI details and the [architecture decisions](docs/architecture.md) for the runtime contract.

Run `momotron selftest` and the [slow install test](docs/handoff.md#release-check) for release verification.

## License

MIT. See [LICENSE](LICENSE).
