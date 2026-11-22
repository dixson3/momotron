# momotron

Portable planning with durable, bundle-local process execution — one installable agent skill
plus a small uv-managed Python CLI.

momotron turns an objective into a **plan bundle**: a folder holding the YAML definition,
captured context, reviews, a frozen copy of every process it uses, and the execution ledger.
Copy the folder to another machine and it still validates and reports status; execution resumes
after rebinding local paths and reconciling any interrupted work.

For a guided explanation, read [How Momotron works](docs/how-momotron-works.md), or open the
[self-contained HTML narrative](docs/how-momotron-works.html) locally. It includes BPMN 2.0
process diagrams rendered by bpmn-js and UML views rendered by Mermaid, with editable sources.

- **One skill**, `momotron`: plan → review → approve → execute — and the planning order itself
  is a configurable process, not prose in the skill.
- **Processes as data.** Planning, review and research are replaceable, composable process
  bundles (YAML + agent prompts + scripts), rendered as clickable BPMN diagrams with a
  Mermaid plan-dependency overview.
- **Verified transitions.** Workers submit typed results; a controller proposes a decision;
  the runner enforces checks, budgets, digests and gates before accepting the node. Exit 0
  alone never completes a task. Human decisions require operator authorization; actor labels
  are provenance, not an authentication system.
- **Default backend.** The YAML runner stores its state in the bundle and requires Python ≥ 3.12 and PyYAML. The optional PIM backend uses a native binding. See [PIM setup](docs/pim-backend.md).

## Install

Skill discovery, the CLI and project configuration have separate scopes. Installing one does
not install the others.

| Scope | What it provides | How to use it |
| :-- | :-- | :-- |
| Checkout | Source and a project-local CLI after `uv sync` | `uv run momotron …` from the checkout |
| Project skill | Agent discovery in the selected project's skill directory | Run the skills installer from that project |
| User skill | Agent discovery across projects for the selected agent | Add `--global` to the skills installer |
| User CLI | A `momotron` executable on the uv tools PATH | `uv tool install --from <source> momotron` |
| Project config | `.momotron/` and a plans directory | `momotron init`; this does not install the skill |

The skill tree is self-contained. The example pins the `npx skills add` installer to the tested
version and installs a project-scoped copy for Claude Code:

```bash
npx --yes --package=skills@1.8.1 skills add dixson3/momotron --skill momotron --agent claude-code --copy -y
# User scope: add --global. For another agent, select its supported installer name.
# Local source: replace dixson3/momotron with /path/to/momotron.
```

GitHub access is required if the repository is private. Node.js is used for skill installation
and for provisioning optional diagram-renderer packages; execution uses uv-managed Python 3.12
or newer. The tested project install above writes
`.claude/skills/momotron/`; destination paths vary by agent and scope.

Choose a CLI entry point:

```bash
# Develop from this checkout; uv sync creates an editable installation in .venv.
uv sync
uv run momotron version

# Use an installed skill without a separate CLI installation.
uv run .claude/skills/momotron/scripts/momotron.py version

# Run once from a checkout or Git source.
uvx --from /path/to/momotron momotron version
uvx --from git+https://github.com/dixson3/momotron momotron version

# Optional: install the CLI for use across projects.
uv tool install --from git+https://github.com/dixson3/momotron momotron
```

The examples below use `momotron` as shorthand: use the installed command, `uv run momotron`
in a checkout, or the skill's `uv run …/scripts/momotron.py` entry point. PyPI publication is
not part of this release. For a refreshed one-shot checkout build, use
`uvx --refresh --from /path/to/momotron momotron …`; use the editable `uv run` path during development.

## Quick start

Fresh projects use the **graph runtime** (an EDN plan under `.momotron/plans/<plan>/`, one pim
store per run; needs an installed pim release, see [graph runtime](docs/graph-runtime.md)):

```bash
momotron init                                   # .momotron/config.json {"engine": "graph"}, .momotron/plans/
momotron new demo                               # .momotron/plans/demo/plan.edn from the example
momotron plan start demo --actor alice          # validate, start the run, hand out the first review packet
momotron graph plan-next demo                   # the foreground planning loop (plan-submit, plan-revise)
momotron status demo                            # revisions, runs, controller, open requests
momotron run demo --workspace ../checkout       # the controller session executes; wait for its turn
momotron graph answer demo --request R --generation 1 --choice approve --actor alice
momotron resume demo                            # reopen the same store after any restart
momotron graph publish demo --workspace ../checkout
```

**Legacy YAML bundles** keep their own engine. A project is legacy when its config sets
`"engine": "yaml"`, pins `plans_root` (the old `momotron init` wrote `"plans_root": "Momotron"`)
or its plans root already holds a bundle; `momotron status` (no argument) lists every plan with
the engine that owns it, and `status`, `run`, `resume` and `render` on a bundle use the YAML
engine in place. `momotron init --engine yaml` / `new --engine yaml` start a new legacy project or
bundle; `momotron convert <bundle> --name <plan>` converts a bundle's plan to a graph plan with a
loss report (`conversion.json`), leaving the bundle unchanged.

Planning as a process on the YAML engine:

```bash
momotron init --engine yaml
momotron plan start demo --objective "Ship the demo" --request "Ship the demo by Friday" --actor alice
momotron run demo                               # work-ready → do the node from its packet → submit → run …
momotron plan answer demo --question q1 --text "EU only" --actor alice      # when a node asks
momotron gate demo --node planning/scope/scope-approval --outcome approve --actor alice --evidence "scope ok"
momotron review start demo --actor alice        # the published candidate goes to review
momotron run demo                               # complete/submit review packets until approval is ready
momotron approve demo --actor alice --evidence "reviewed"
momotron run demo --bind repo=$PWD              # product execution
```

The manual YAML path:

```bash
momotron init --engine yaml                     # .momotron/ support files, ignored cache
momotron new demo --title "Demo" --objective "Ship the demo"
$EDITOR Momotron/demo/plan.yaml                 # steps, checks, gates, bindings
momotron freeze demo && momotron validate demo
momotron review start demo --actor alice        # operator starts the review
momotron run demo                               # work-ready → do the node → submit → run …
momotron approve demo --actor alice --evidence "reviewed"
momotron run demo --bind repo=$PWD              # product execution
```

The examples show lifecycle checkpoints, not an unattended script. Repeat `run` and handle its
packet or human request at each checkpoint. `approve` cannot bypass unfinished review.
If `plan start` reports an error, inspect `plan status` before retrying: planning state may
already exist, and corrected bindings can be supplied to `run`.

Every verb prints one JSON envelope with a `result` of `ok`, `work-ready` (exit 10),
`blocked-human` (11), `in-progress` (12), `completed` (0), `failed` (1) or `error` (2).

## Running and resuming

| Verb | Purpose |
| :-- | :-- |
| `plan start` / `plan status` | Start the planning workflow (creating the bundle) / show rounds, candidate, questions |
| `plan answer` / `plan authorize` | Answer a planning question / record standing authorization to start candidate reviews |
| `plan revise` / `plan extend` / `plan cancel` / `plan adopt` | Human round control: new revision round, more rounds, stop, record a manual edit |
| `ready` / `next` | Report eligible work / emit the next context packet without claiming |
| `claim` / `submit` / `decide` | Start an attempt / record a worker result / apply a verified controller decision |
| `gate` / `approve` | Record a human gate decision / approve the current candidate |
| `run` | Coordinate claim → dispatch → submit → decide until someone else must act |
| `resume` / `recover` | Reconcile interrupted attempts / record the human's reconciliation |
| `successor` | Amend a started plan as a new bundle with fresh state |
| `render` / `serve` / `feedback import` | HTML view / comment Save to disk / snapshot comments into `reviews/` |
| `adapter status` / `adapter cancel` | Inspect or cancel a dispatched attempt |

**`run` is an invocation, not a background scheduler.** It advances automatic steps and returns
when a worker, an adapter or a human must act. With `current`, the caller does the packet's work,
submits its result and calls `run` again. With background acpx work, the caller calls `run`
again to collect the result and apply the decision. A healthy adapter process does not mean the
plan is advancing. `awaiting-decision` is not `succeeded`; completion is the ledger's product-run
`completed` state.

**Resume anywhere:** use `momotron status <plan>` to inspect the ledger and `momotron run <plan>`
to continue ordinary execution. Use `momotron resume <plan>` to reconcile a suspected interruption;
it may block attempts for human recovery. Rebind relocated checkouts with `--bind`. Interrupted
attempts are never retried automatically.

### Adapters

- `current` (default) — the calling agent session does each node from its packet.
- `command` — a fresh harness session per node. Configure in `.momotron/config.json`:
  `{"command_adapter": {"argv": ["claude", "-p", "Follow the momotron packet at {packet}; write the result to {result}"], "timeout": 3600}}`.
- `acpx` — background [acpx](https://www.npmjs.com/package/acpx) sessions, fresh per attempt by
  default, with a durable receipt, `adapter status` and `adapter cancel`. Defaults: agent `claude`,
  timeout 1800 s, permission `approve-all` (the worker must be able to write its result file;
  narrow it with `acpx.permission`). Optional `acpx.model` and `acpx.config` (string option
  values) are checked against what the agent advertises and must be acknowledged before the
  prompt runs; an unsupported value fails the attempt instead of using the agent default.
  Session names are derived from the bundle identity, so bundles sharing a checkout never
  collide; `adapter status` shows the recorded identity and whether the session is still the
  one recorded.

## Progress, supervision and live trials

```bash
momotron progress emit demo --attempt product:s1#1 --kind checkpoint --seq 1 --data '{"artifact": "notes.md"}'
momotron progress show demo --attempt product:s1#1
momotron supervise run demo --ticks 3 --interval 30
momotron supervise status demo
momotron advise probe demo
momotron trial status demo
```

Progress events keep three clocks apart: liveness (anything reported), worker assertions and
runner-verified evidence (a hashed artifact or the node's own checks). `supervise` runs in the
foreground and only reports, requests checkpoints and escalates. Agent steps may opt into shared
acpx sessions per group and role (`executor.session`); the default stays one fresh session per
attempt. The advisor (`config.advisor`) is rules-only until a completed capability probe observes
no requested file, shell or worker effects. That probe is evidence about the tested operations,
not an OS sandbox or proof of universal isolation; use only a trusted backend with independently
restricted tools. `trial` keeps the budget, prompt reservations and child decisions of an
operator-authorized live trial; `momotron status` shows evidence with its source and age.
The supervised live-evaluation process is supplied by the execution bundles in this repository,
not installed as a built-in catalog process.

## Plan diagrams and browser review

```bash
momotron diagrams setup                 # once per build machine; compatible globals/Chrome preferred
momotron diagrams status
momotron render demo
momotron serve demo                     # optional loopback server for saving comments
```

The top-to-bottom dependency overview uses **Mermaid**. Planning, revision, review and product
processes use **bpmn-js**, generated from actual BPMN 2.0 XML with explicit layout coordinates:
one vertical view per process instance, with subprocesses collapsed into shapes that open nested
panels. The product overview and workflow come first; planning, revision and review detail
follow. Nodes remain clickable and keyboard-accessible; details, ledger status and comment
targets use Momotron's canonical IDs. Each view can download its `.mmd` or `.bpmn` source.

Setup pins bpmn-js 18.31.1, Mermaid 12.3.0 and Playwright 1.58.0 and provisions missing build
dependencies explicitly. Rendering runs offline; a missing setup reports an actionable error
without overwriting the existing review. The exported HTML embeds SVG and works without these
packages or network access. The runtime still uses Momotron YAML and graph semantics; generated
BPMN is a non-executable view, not a new execution format. See the skill's
[diagram guide](skills/momotron/references/diagrams.md) for cache and setup details.

## Configuration

Precedence: built-in → `~/.config/momotron/config.json` (honours `XDG_CONFIG_HOME`) →
project `.momotron/config.json` → `--set key=value`. `momotron config` shows every value and
the tier that supplied it.

| Key | Default | Meaning |
| :-- | :-- | :-- |
| `plans_root` | `Momotron` | Where bundles live (relative to the project root, or absolute) |
| `review_process` | `planning-review` | Process used by `review start` |
| `default_adapter` | `current` | Adapter for agent tasks |
| `controller` | `rules` | `rules` (deterministic) or `agent` (fresh session via the command adapter) |
| `max_review_cycles` | `5` | Review runs per bundle before a human must `--extend` |
| `planning_process` | `planning` | Initial-round planning workflow frozen by `plan start` |
| `revision_process` | `planning-revision` | Workflow for each revision round |
| `max_revision_rounds` | `3` | Revision rounds before a human must `plan extend` |
| `processes` | — | Map of process id → catalog id, local path or inline definition |

## Customizing processes

A process is an OKF bundle: `process.yaml`, `agents/`, `scripts/`, `context.md`, `index.md`,
`log.md`. Put one at `.momotron/processes/<id>/` (project) or
`~/.config/momotron/processes/<id>/` (user), or reference it from config. Project overrides
user overrides the built-in catalog, always by **whole process ID** — there is no inheritance
or graph patching. Supported nodes: `start`, `end`, `task` (agent or script; planning
processes may also use runner-owned `builtin` operations and `candidate: stage` drafting),
`subprocess`, exclusive `gateway`, human `gate`. `freeze` copies the whole closure into the
plan, and `plan start` freezes the planning workflow into `planning/workflow/`, so later
catalog or config edits never change an approved plan or an in-flight planning run.

**Planning catalog.** `planning` composes `planning-scope` → `planning-investigate` →
`planning-draft` → `planning-review-handoff`; `planning-revision` runs each revision round;
`planning-with-research` puts the `research` process before drafting (`plan start --workflow
planning-with-research --param research_question="…"`). Keep staging → publication → review
on an unavoidable path: current validation checks ancestor presence, not every selected branch.
The planning workflow stays frozen, but new candidates re-resolve their product/review process
sources. Keep those sources available when continuing drafting after relocation.

- **Replace a component**: a project process with the same ID (e.g. `planning-draft`) wins;
  see `skills/momotron/examples/planning-draft/`.
- **Wrap**: a new process with a **distinct ID** that references the built-in components as
  subprocesses, selected by `planning_process` or `--workflow`; see
  `skills/momotron/examples/planning-assessed/`. Reusing the base's ID is rejected as a
  recursive reference.
- **Approval authority**: a replacement review process must contain a human gate and should
  name its product approval gate with `approval_gate`. Only that gate's `approve` authorizes
  product work — never a scope gate, planning completion, a worker or a controller.

**Migration.** Bundles and ledgers from before planning keep working: the ledger is upgraded
on read (schema 1 → 2, `planning: null`) without touching existing approvals, and the
manual workflow never creates planning state. A review process with more than one root-level
approve gate must add `approval_gate` before it can be frozen again. A review gate `reject`
now ends the run `rejected` rather than `revision-required`.

## Target binding

Plans name logical bindings (`bindings: {repo: {description: …}}`) and tasks run in them
(`executor.cwd: repo`). Supply the machine path at execution with `--bind repo=/path`; it is
recorded in the ledger as an observation, never written into `plan.yaml`.

Planning can use a checkout before any product plan exists: a planning workflow node with
`executor.cwd: repo` (or `plan start --planning-binding repo`) declares the name, and
`plan start … --bind repo=/path` or `run … --bind repo=/path` supplies it. A bundle moved
to another machine keeps the logical name and must be rebound (`binding-stale` otherwise).
`--request` is always literal text; use `--request-file` to read the request from a file.

## Optional PIM backend

YAML is the default backend and needs nothing extra. An optional backend keeps plan and process
state in PIM EDN documents. It is used only through the separate `momotron pim …` verbs and
only after an explicit opt-in (`--set backend=pim` or config `backend: pim`). The `pim` native
binding is not installed with Momotron; build it separately from a local PIM checkout
(`momotron pim binding …`). Concurrent CLI workers on one PIM workspace need distinct
`--claimant` / `MOMOTRON_CLAIMANT` values. Review, approval, the `acpx` adapter, progress and
supervision remain YAML-only. See [docs/pim-backend.md](docs/pim-backend.md).

An installed pim release needs no build: set config `pim.site` to its binding directory
(`~/.local/share/pim/releases/<rev>/pim-py/site`) in `~/.config/momotron/config.json`;
`momotron pim binding` reports the file, contract, manifest digest and source revision in use.

## Graph runtime plans (default)

The graph runtime keeps an issue-app plan in a portable plan directory,
`.momotron/plans/<plan>/plan.edn`, and gives every run its own pim store under
`runs/<run-id>/store` with pinned inputs. Before creating anything it checks that the installed
pim serves contract `pim-plan-contract` v1 and the capabilities the runtime uses.

```bash
momotron graph new my-plan
momotron graph start my-plan     # validate, create the run and its store, report ready work
momotron graph resume my-plan    # reopen the same store
momotron graph rerun my-plan     # explicit: a fresh run id and store
```

Process tasks run bundled, digest-pinned tools (`skills/momotron/tools/`) or agent roles, and
report each attempt to pim with its attempt id and result digest.

```bash
momotron graph execute my-plan --workspace ../checkout   # prompt the controller session; returns a receipt
momotron graph observe my-plan                           # heartbeat, graph state, open requests
momotron graph answer my-plan --request R --generation 1 --choice approve --actor me
momotron graph execute my-plan --workspace ../checkout   # resume in the same controller session
momotron graph publish my-plan --workspace ../checkout   # result.edn: outcome, graph export, digests
momotron graph inspect .momotron/plans/my-plan/runs/20261122-01   # offline verify + provenance
```

The normal verbs (`new`, `plan start`, `status`, `render`, `run`, `resume`) route graph plans here;
see [docs/graph-runtime.md](docs/graph-runtime.md).

## Limitations

- A BPMN-*inspired* subset, not BPMN 2.0: no parallel/inclusive/event gateways or XML
  interchange; bounded rework instead of graph loops. Normal coordination selects work in
  declaration order, while low-level claims can start different ready nodes concurrently.
- Only local filesystems for ledgers; no network filesystems or automatic multi-clone merge.
- Process references are catalog ids, local paths or inline definitions — never URLs.
- External side effects are not exactly-once: an ambiguous dispatch needs human `recover`.
- The supervised live trial and rollout were skipped. Provider efficacy and resilience remain
  unverified. See [validation and limitations](docs/validation/current-state.md).
- Human gates rely on the calling harness honoring operator authorization. Local processes
  with write access can invoke the CLI or alter files; actor strings are not identities verified
  by an authentication service.
- The planning workflow uses bounded new runs for revisions.
- Do not run `freeze` concurrently with claims or gates: source review identified a
  lock-check/replacement race. Other conformance gaps, including progress replay and archived
  handoff evidence, are listed in [current validation](docs/validation/current-state.md).
- Review starts need a human: either `review start` each time or recorded standing
  authorization (`plan authorize`); an extension of review cycles or revision rounds is
  always a separate human decision.
- Saving comments needs `momotron serve`; a `file://` page is read-only.

## Development

```bash
uv sync
uv run momotron diagrams setup
uv run pytest
uv run ruff check .
```

See the [architecture decisions](docs/architecture.md) and the [requirement-to-test matrix](docs/requirements-matrix.md).

MIT License, © 2026 James Dixson.
