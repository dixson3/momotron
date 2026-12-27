# Momotron

Momotron plans, reviews and executes work as an EDN graph. Each run has a PIM store with pinned inputs, durable attempts and recorded human decisions. By default the store is one EDN file in the run directory; set `pim.store` to `"ladybug"` for a Ladybug store ([run store backends](docs/graph-runtime.md#run-store-backends)). For an overview of the lifecycle, see [How Momotron works](docs/how-momotron-works.md) or the [standalone HTML edition](docs/how-momotron-works.html).

[Compare Momotron with Gas City](docs/orchestration-roadmap.md) and follow the work on independent supervision, worker pools, operator handoff and shared Casefile storage.

## Install

Use uv-managed Python 3.12 or newer and install the native PIM binding separately. Momotron requires `pim-plan-contract` v3 and the capabilities and binding features checked by `momotron graph binding`. The binding handles publication and restore without a `pim` executable on PATH. See the [PIM installation guide](docs/pim-backend.md#using-an-installed-pim-release-supported) and [upgrade instructions](docs/pim-backend.md#upgrading-pim).

Install both skills from a checkout with `npx --yes --package=skills@1.8.1 skills add /path/to/momotron --skill momotron momorun --agent claude-code --copy -y`. Add `--global` for user scope. Use the installed Momotron skill's `scripts/momotron.py` with `uv run`, or install a standalone CLI with `uv tool install --from /path/to/momotron momotron`.

The [Momorun companion skill](skills/momorun/SKILL.md) adds isolated milestone delivery with Astra reviewers, a Sol implementation worker and progress reports to the existing graph runtime.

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

Edit the EDN plan at the `plan_file` reported by `momotron new`. Follow each planning packet and submit its result with `graph plan-submit`. Use `graph observe` to see controller state and interventions. An operator answers through `graph answer` using the request ID, generation and recorded choice. A rejected decision gate blocks downstream work. `resume` reopens the same store. `graph rerun` creates a fresh one.

### Choose a plan collection

Set `"plans_root": "docs/plans"` in `.momotron/config.json` and run `momotron init` to use a project-relative collection. The default is `.momotron/plans`. Use `momotron config show` to check the resolved path. Bare names use the current collection. After changing roots, pass the original plan directory explicitly with `--project` to reopen its state. See [plan selection and layout](docs/graph-runtime.md#plan-selection).

### Generate plan identifiers

Set these values in `.momotron/config.json` to generate identifiers for new plans.

```json
{
  "plans_root": "docs/plans",
  "plan_name_template": "mplan-{seq}-{hash}-{name}",
  "plan_sequence_width": 3
}
```

Run `momotron init` and `momotron new demo`. A fresh collection can return a `plan` such as `mplan-001-k8s2q-demo` and a `plan_file` under `docs/plans/mplan-001-k8s2q-demo/`. Use the returned `plan` for commands such as `momotron plan start`, or pass the returned `path` explicitly with the same `--project` after changing collections. Use the separately reported `run_dir` for local run records. A project without `plan_name_template` uses the requested name directly. A template uses `{seq}`, `{hash}`, and `{name}` once each. Sequence width is a minimum, and `{hash}` uses five characters from `a-z` and `0-9`. Requested and generated names start with an ASCII letter and fit in 63 characters. See the [naming and allocation rules](docs/graph-runtime.md#generated-plan-identifiers).

### Choose a controller

`momotron run demo` advances a fresh run with a local Python controller. It waits until completion, failure or a decision. Only worker attempts use acpx. `momotron graph execute demo` detaches and returns the launch ID and PID. Add `--wait` to follow that launch. `--wait-timeout 90` limits how long you wait, and `--timeout 3600` gives each new worker attempt an hour. The native loop has no turn deadline.

Select `--controller agent` on the first launch for a separate acpx controller session. Later launches reuse the run's mode and protocol. Existing two-session runs use agent mode. Momorun selects agent mode explicitly for both pi sessions. Check the receipt under `controller/<launch-id>/receipt.json` or use `momotron graph observe demo` before relaunching.

At exit 11, inspect the request, generation, reason and options. Relay the operator's choice with `graph answer`. At exit 12 check for `foreground` and use `graph okf-context` and `graph worker-reply` for the indicated attempt. Run `momotron run demo` again after the decision or reply. After an interruption, keep the same workspace and store, check `resume`, then explicitly execute the same run. Inspect unknown effects before retrying. See [launch and recovery](docs/graph-runtime.md#execution-controller-worker-and-observer).

## Read a local OKF bundle

For a started plan, select the source explicitly. Basic research needs no bundle or optional setup. Run setup once with network access for official scanning and validation. Preflight and research work offline.

```sh
momotron okf setup
momotron okf preflight
momotron graph research demo --name budget --question 'What is the budget?' --okf-root .okf
momotron graph research demo --name audit --question 'Which sources disagree?' --okf-root docs/knowledge --okf-validation required --okf-strict
momotron graph plan-next demo
momotron graph research-read demo --attempt "$ATTEMPT" --member index.md
```

Use the active retrieval attempt for `ATTEMPT`. The [research instructions](docs/graph-runtime.md#local-okf-research) cover manual reads, citations, recovery and archive verification.

## Review an OKF update

Use the bundled `okf-sync` process on a single issue to revise a local bundle from accepted evidence. The [runnable example](skills/momotron/graph/examples/okf-sync/README.md) includes a plan, an initial bundle, a selection with real SHA-256 values and a deterministic proposal. Copy its `workspace/` first. Keep the evidence outside the destination. Set `:bundle`, `:selection`, `:selection_sha256` and `:strict` on the issue. Omit `:process "okf-sync"` on issues that need no synchronization. Other plans can start and validate with an empty optional cache.

Run `momotron okf setup` explicitly while connected. Keep that uv cache available offline. A run pins its approved consumer and generator independently, including the packaged fallback for each. The controller checks the workspace, evidence and destination again on resume. A foreground comparison can propose edits. The operator sees a tree preview for more than ten planned files and reviews the exact diff before a write. Inspect the citations, lost verification and warnings before approving. Rejection or stop keeps the issue blocked. A supported no-change result has its own receipt.

Use `momotron graph observe` to find a paused request. Keep the checkout, private cache and intent together after a crash. Read the [review and recovery procedure](docs/graph-runtime.md#review-and-apply-a-selected-okf-revision) before retrying an interrupted update or publishing a changed checkout. It covers evidence selection, the foreground reply, partial installation, reconciliation, acknowledgement replay and drift checks.

## Review and publish

```bash
momotron render demo
momotron serve demo
momotron feedback import demo
momotron graph publish demo --workspace ../checkout --refuse-drift
momotron graph verify "$RUN_DIR"
```

The HTML review page includes nodes, dependencies and run history. The loopback review server saves comments into the page. Feedback import writes snapshots under `reviews/` in the plan's review directory.

A `format` key in `.momotron/policy.json` names formatters that run on a worker's declared files before their digests are accepted. `graph publish` reports declared files that changed afterwards as `drift`.

If publication finds a credential, the operator decides whether to rerun or use `--allow-secrets` to publish a private record. For a published EDN run, `graph sanitize demo --dest ../shareable-run --values-file ../values.txt` creates a separate copy for sharing. See [credential handling](docs/graph-runtime.md#credential-handling).

Use the reported `run_dir` for `RUN_DIR`. New runs use `run/` under the plan state base, and historical `runs/` records retain their layout. Keep run data local. Git tracks plan sources and default revision snapshots, and `init` keeps new run history local. A clone receives the tracked files. Before removing a delivery worktree, [retain and verify the published record in the surviving checkout](docs/graph-runtime.md#retain-a-published-run-before-worktree-cleanup).

## Development

Use `uv sync` and `uv run pytest`. PIM-backed tests require an installed binding. See the [graph runtime guide](docs/graph-runtime.md) for CLI details and the [architecture decisions](docs/architecture.md) for the runtime contract.

Run `momotron selftest` and the [slow install test](docs/handoff.md#release-check) for release verification.

Prepare the separate OKF test cache explicitly before the offline integration suite. This setup can download the locked dependency. The installation tests also build distributions and exercise an explicit setup phase.

```sh
uv run --no-project -m tests.test_okf_env
MOMOTRON_PIM_REQUIRE=1 uv run --offline pytest -q tests/test_okf_*.py
```

## License

Momotron uses the [MIT license](LICENSE). The bundled OKF guides, references and scripts carry their [upstream Apache-2.0 license](skills/momotron/tools/okf/LICENSE.md) and [attribution](skills/momotron/tools/okf/manifest.json).
