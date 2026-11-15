# momotron

Portable planning with durable, bundle-local process execution — one installable agent skill
plus a small uv-managed Python CLI.

momotron turns an objective into a **plan bundle**: a folder holding the YAML definition,
captured context, reviews, a frozen copy of every process it uses, and the execution ledger.
Copy the folder to another machine and it still validates, reports status and resumes.

- **One skill**, `momotron`: plan → review → approve → execute — and the planning order itself
  is a configurable process, not prose in the skill.
- **Processes as data.** Planning, review and research are replaceable, composable process
  bundles (YAML + agent prompts + scripts), rendered as clickable BPMN-inspired diagrams.
- **Honest execution.** Workers submit typed results; a controller proposes a decision; the
  runner verifies checks, budgets, digests and gates before recording anything. Exit 0 is
  never success, and agents can never pass a human gate.
- **No Rust, no beads, no database.** Python ≥ 3.12, PyYAML, `uv`.

## Install

The skill directory is self-contained, so the Vercel `skills` installer works:

```bash
# private repository (requires GitHub access to dixson3/momotron)
npx skills add dixson3/momotron --skill momotron
# or from a local checkout
npx skills add /path/to/momotron --skill momotron -y
```

Node.js is needed only for installation. Run the CLI from the installed skill or from a
checkout:

```bash
uv run ~/.claude/skills/momotron/scripts/momotron.py version     # installed skill (path varies by agent)
uvx --from /path/to/momotron momotron version                   # checkout
uvx --from git+https://github.com/dixson3/momotron momotron version   # authenticated Git
```

PyPI publication is not part of this release. uvx caches the wheel it builds from a local
checkout and does not notice source edits without a version change; after updating a checkout
use `uvx --refresh --from /path/to/momotron momotron …`.

## Quick start

Planning as a process (the skill's default path):

```bash
momotron init
momotron plan start demo --objective "Ship the demo" --request "Ship the demo by Friday" --actor alice
momotron run demo                               # work-ready → do the node from its packet → submit → run …
momotron plan answer demo --question q1 --text "EU only" --actor alice      # when a node asks
momotron gate demo --node planning/scope/scope-approval --outcome approve --actor alice --evidence "scope ok"
momotron review start demo --actor alice        # the published candidate goes to review
momotron approve demo --actor alice --evidence "reviewed"
momotron run demo --bind repo=$PWD              # product execution
```

The manual path is unchanged:

```bash
momotron init                                   # .momotron/ support files, ignored cache
momotron new demo --title "Demo" --objective "Ship the demo"
$EDITOR Momotron/demo/plan.yaml                 # steps, checks, gates, bindings
momotron freeze demo && momotron validate demo
momotron review start demo --actor alice        # operator starts the review
momotron run demo                               # work-ready → do the node → submit → run …
momotron approve demo --actor alice --evidence "reviewed"
momotron run demo --bind repo=$PWD              # product execution
```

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

**Resume anywhere:** `momotron resume <plan>` then `momotron run <plan>`, from any session or
machine with the bundle. Interrupted attempts are never retried automatically.

### Adapters

- `current` (default) — the calling agent session does each node from its packet.
- `command` — a fresh harness session per node. Configure in `.momotron/config.json`:
  `{"command_adapter": {"argv": ["claude", "-p", "Follow the momotron packet at {packet}; write the result to {result}"], "timeout": 3600}}`.
- `acpx` — one background [acpx](https://www.npmjs.com/package/acpx) session per node, with a
  durable receipt, `adapter status` and `adapter cancel`. Defaults: agent `claude`,
  timeout 1800 s, permission `approve-all` (the worker must be able to write its result file;
  narrow it with `acpx.permission`). Optional `acpx.model` and `acpx.config` (string option
  values) are checked against what the agent advertises and must be acknowledged before the
  prompt runs; an unsupported value fails the attempt instead of using the agent default.
  Session names are derived from the bundle identity, so bundles sharing a checkout never
  collide; `adapter status` shows the recorded identity and whether the session is still the
  one recorded.
- **Herdr** — planned as a future adapter; not supported in this release.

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
attempt. The advisor (`config.advisor`) is rules-only until a capability probe shows its backend
cannot write files, run shell commands or launch workers. `trial` keeps the budget, prompt
reservations and child decisions of an operator-authorized live trial; `momotron status` shows
each piece of evidence with its source and age.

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
planning-with-research --param research_question="…"`). Contracts: a publish follows a
`candidate: stage` node; a review handoff follows a publish.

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

## Limitations

- A BPMN-*inspired* subset, not BPMN 2.0: no parallel/inclusive/event gateways, no XML
  interchange, one node at a time; bounded rework instead of loops.
- Only local filesystems for ledgers; no network filesystems or automatic multi-clone merge.
- Process references are catalog ids, local paths or inline definitions — never URLs.
- External side effects are not exactly-once: an ambiguous dispatch needs human `recover`.
- The acpx adapter is verified against a deterministic fake; live acpx runs were not
  certified in the bootstrap or for planning (see `docs/validation/bootstrap.md`).
- Planning runs one node at a time; there is no parallel planning, no graph patching and no
  database. Revision is bounded rounds, never a graph cycle.
- Review starts need a human: either `review start` each time or recorded standing
  authorization (`plan authorize`); an extension of review cycles or revision rounds is
  always a separate human decision.
- Saving comments needs `momotron serve`; a `file://` page is read-only.

## Development

```bash
uv sync && uv run pytest && uv run ruff check .
```

The specification is [SPEC.md](SPEC.md); requirement coverage is enforced by
`tests/test_coverage.py`. MIT License, © 2026 James Dixson.
