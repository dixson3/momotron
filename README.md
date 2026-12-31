# Momotron

Momotron plans, reviews and executes work as an EDN graph. Each run has a PIM store with pinned inputs, durable attempts and recorded human decisions. By default the store is one EDN file in the run directory; set `pim.store` to `"ladybug"` for a Ladybug store ([run store backends](docs/graph-runtime.md#run-store-backends)). For an overview of the lifecycle, see [How Momotron works](docs/how-momotron-works.md) or the [standalone HTML edition](docs/how-momotron-works.html).

[Compare Momotron with Gas City](docs/orchestration-roadmap.md) and follow the work on independent supervision, worker pools, operator handoff and shared Casefile storage.

## Install

Use uv-managed Python 3.12 or newer and install the native PIM binding separately. Momotron requires `pim-plan-contract` v3 and the capabilities and binding features checked by `momotron graph binding`. The binding handles publication and restore without a `pim` executable on PATH. See the [PIM installation guide](docs/pim-backend.md#using-an-installed-pim-release-supported) and [upgrade instructions](docs/pim-backend.md#upgrading-pim).

Install both skills from a checkout with `npx --yes --package=skills@1.8.1 skills add /path/to/momotron --skill momotron momorun --agent claude-code --copy -y`. Add `--global` for user scope. Use the installed Momotron skill's `scripts/momotron.py` with `uv run`, or install a standalone CLI with `uv tool install --from /path/to/momotron momotron`.

The [Momorun companion skill](skills/momorun/SKILL.md) adds isolated milestone delivery with Astra reviewers, a Sol implementation worker and progress reports to the existing graph runtime.

Run `momotron graph binding` and check `supported: true` and `stores.edn: true` (or `stores.ladybug: true` for Ladybug) even on `result: ok`. Inspect `problems` and `store_problems`. Identify the imported module by `file` and `source_revision`. The reported `site` may be a fallback checkout. `b1ad0f6` is a baseline. Check `pim-plan-contract` v3, required capability versions and binding features. `momotron selftest` exercises both backends with a scripted worker. For real execution, install acpx 0.27.4, configure the chosen adapter and confirm it can authenticate and use the intended model. See the [store upgrade checks](docs/pim-backend.md#upgrading-pim) before changing a Ladybug schema. Inventory affected runs, clear any hard stop safely under the compatible binding or defer, and wait for controller and owner exit. With approval rebuild each affected Ladybug run once with `momotron graph rebuild PLAN --run ID`, then verify reopening. EDN has no rebuild.

## Quick start

In a new project root with the default EDN backend, use Bash and set EDITOR to an editor executable. Run each group interactively. Set PLAN and PLAN_FILE from the returned `plan` and `plan_file` before editing. Replace the example objectives and criteria with reviewable work. Save before starting. Use your own actor in place of alice.

```bash
momotron graph binding
momotron init
momotron new demo
```

```bash
"$EDITOR" "$PLAN_FILE"
code=0
momotron plan start "$PLAN" --actor alice || code=$?
```

Check `code` and the JSON after each call, including under `set -e`. Set RUN from `run_id` and PROJECT to the original absolute project root. Keep this shell in PROJECT for all planning calls and store each reply outside tracked sources. Exit 10 with `result: work-ready` is work. For the first review, set ATTEMPT from `attempt` and read `packet_path`. Have the assigned reviewer follow the packet’s role and output contract and save its JSON as reply.json. An immediate next call would return this same attempt.

```bash
momotron graph plan-submit "$PLAN" --run "$RUN" --attempt "$ATTEMPT" --result reply.json
code=0
momotron graph plan-next "$PLAN" --run "$RUN" || code=$?
```

Repeat the submission and next call for each new role packet. Replace ATTEMPT and reply.json each time. Give independent review and red-team roles the same pinned subject without sharing their current answers. If `kind: revision` arrives at exit 10, edit the source and write dispositions.json mapping each returned finding ID to its actual disposition, for example `{"FINDING_ID":"fixed"}`. Then repeat both reviews on the new revision.

```bash
"$EDITOR" "$PLAN_FILE"
momotron graph plan-revise "$PLAN" --run "$RUN" --dispositions dispositions.json
code=0
momotron graph plan-next "$PLAN" --run "$RUN" || code=$?
```

On a human wait, apply the [decision checks](#choose-a-controller) and return to planning with plan-next after an authorized answer. Stop on errors. Only after `result: completed` with `state: validated` for the edited subject, set WS to the canonical absolute checkout and launch once.

```bash
momotron run "$PLAN" --project "$PROJECT" --workspace "$WS"
```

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

`momotron run "$PLAN" --project "$PROJECT" --workspace "$WS"` advances the latest run with a local Python controller. It waits until completion, failure or a decision. Only worker attempts use acpx in native mode. Set positive whole-second budgets. If the caller times out (12), inspect the current launch before continuing. `momotron graph execute "$PLAN" --project "$PROJECT" --run "$RUN" --workspace "$WS" --acpx-agent "$AGENT"` detaches and returns the launch ID and PID. Add `--wait` to follow that launch. `--wait-timeout 90` limits how long you wait, and `--timeout 3600` gives each new worker attempt an hour. The native loop has no turn deadline.

The worker and agent prompt limits default to 1800 seconds each. Native waits have no default caller limit. Agent waits allow the prompt limit plus 120 seconds. Use `--controller-timeout` only in agent mode and `--wait-timeout` only when waiting. Select `--controller agent` on the first launch for a separate acpx controller session. Later launches reuse the run's mode and protocol. Existing two-session runs use agent mode. Momorun selects agent mode explicitly for both pi sessions. Check the receipt under `controller/<launch-id>/receipt.json` or use `momotron graph observe demo` before relaunching.

Record the absolute project, plan path, run ID, store identity, canonical workspace, mode, adapter and model. Keep these on every follow-up, even after changing directories. Workspace defaults to project root. Observe with `momotron graph observe "$PLAN" --project "$PROJECT" --run "$RUN"`. A timeout can leave a live controller. Wait for it and all surviving writers.

* Exit 11 requires attention. Check `interventions` or agent `observe.interventions` against current observation. Filter `graph interventions` history to open entries. For a current request only, relay the operator's listed choice with `momotron graph answer "$PLAN" --project "$PROJECT" --run "$RUN" --request "$REQUEST" --generation "$GENERATION" --choice "$CHOICE" --actor "$OPERATOR"`. Inspect rejected gates, recovery holds and verification uncertainty with the operator when no answerable ID and generation exist.
* Exit 12 with `foreground.attempt` for OKF requires `graph okf-context` and `graph worker-reply` for that attempt, using the same project, run and workspace. Reserve `controller-step` and `close` for manual driving on an unowned run. After each supervised reply or decision explicitly continue the same eligible run.
* `graph resume` checks pins and store. It leaves execution idle. After a hard stop inspect `shutdown.complete`, reconcile `gone` receipts with side effects, wait for `live` writers and resolve `unknown` identities with the operator. Confirm the run is current, nonterminal and free of pending writes. Require complete shutdown, operator authorization and eligibility before `graph control-resume PLAN --run ID --project PROJECT --control-generation G --workspace DIR` with the stopped generation. This advances the fence without launching. Follow [same-run recovery](docs/graph-runtime.md#prompt-timeouts-and-recovery).
* For the latest run use `momotron run "$PLAN" --project "$PROJECT" --workspace "$WS"` with configured `acpx.agent`. For an older run use `momotron graph execute "$PLAN" --project "$PROJECT" --run "$RUN" --workspace "$WS" --acpx-agent "$AGENT" --wait`. Direct execution defaults to `claude`. Preserve the pinned mode and any original `--model`. Confirm launch, release, deadline and result and artifact digests before continuing to settle a lost acknowledgement. Preserve uncertain writes and receipts for operator inspection. A hold ends automation. Recheck only after independent restoration evidence and authorization. Replaying an identical accepted outcome settles pending acknowledgement without repeating its effects.

For unattended recovery of native runs across local projects, [register an exact run with the optional service](docs/local-supervision.md). The service respects decision waits, deliberate stops and existing worker ownership.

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
momotron render "$PLAN" --project "$PROJECT"
momotron serve "$PLAN" --project "$PROJECT"
momotron feedback import "$PLAN" --project "$PROJECT"
momotron graph publish "$PLAN" --project "$PROJECT" --run "$RUN" --workspace "$WS" --refuse-drift
momotron graph verify "$RUN_DIR"
```

The HTML review page includes nodes, dependencies and run history. The loopback review server saves comments into the page. Feedback import writes snapshots under `reviews/` in the plan's review directory.

A `format` key in `.momotron/policy.json` names formatters that run on a worker's declared files before their digests are accepted. `graph publish` reports declared files that changed afterwards as `drift`. For verified delivery add `--remote origin --ref refs/heads/main --expected-commit FULL_OID` to the publication command above. Verified delivery checks accepted bytes, HEAD and the remote ref on initial and interrupted publication, even after a terminal node. Ordinary retries after that node reuse saved drift. Completed publication verifies the archive and returns recorded evidence. Check current bytes and refs independently. See [verified delivery](docs/graph-runtime.md#drift-since-acceptance).

If publication finds a credential, the operator decides whether to rerun or use `--allow-secrets` to publish a private record. For a published EDN run, `graph sanitize PLAN --project PROJECT --run ID --dest ../shareable-run --values-file ../values.txt` creates a separate copy for sharing. See [credential handling](docs/graph-runtime.md#credential-handling).

Use the reported `run_dir` for `RUN_DIR`. New runs use `run/` under the plan state base, and historical `runs/` records retain their layout. Keep run data local. Git tracks plan sources and default revision snapshots, and `init` keeps new run history local. A clone receives the tracked files. Before removing a delivery worktree, [retain and verify the published record in the surviving checkout](docs/graph-runtime.md#retain-a-published-run-before-worktree-cleanup).

See the [decision guide](docs/adr/README.md), [Python contracts](docs/specs/README.md) and [requirement checks](docs/requirements-matrix.md). For isolated delivery, [pin the linked checkout](docs/graph-runtime.md#pin-a-linked-checkout) before dispatch.

## Development

Which capability or design decision changes, and how can an independent reader verify it? Apply this question to fixes, migrations, configuration, documentation and direct pushes. Record the expected decision, SPEC, test and operator impact in the issue. Follow [the contributor checks](CONTRIBUTING.md) and run `uv run --frozen python checks/contracts.py --base "$BASE"` with the actual integration base before delivery.

Use `uv sync` and `uv run pytest`. PIM-backed tests require an installed binding. See the [graph runtime guide](docs/graph-runtime.md) for CLI details and the [architecture decisions](docs/architecture.md) for the runtime contract.

Run `momotron selftest` and the [slow install test](docs/handoff.md#release-check) for release verification.

Prepare the separate OKF test cache explicitly before the offline integration suite. This setup can download the locked dependency. The installation tests also build distributions and exercise an explicit setup phase.

```sh
uv run --no-project -m tests.test_okf_env
MOMOTRON_PIM_REQUIRE=1 uv run --offline pytest -q tests/test_okf_*.py
```

## License

Momotron uses the [MIT license](LICENSE). The bundled OKF guides, references and scripts carry their [upstream Apache-2.0 license](skills/momotron/tools/okf/LICENSE.md) and [attribution](skills/momotron/tools/okf/manifest.json).
