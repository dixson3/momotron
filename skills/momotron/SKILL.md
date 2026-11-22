---
name: momotron
description: Plan work as portable OKF bundles through a configurable planning process, review it, and execute it as a durable process graph whose state lives in the bundle. TRIGGER when the operator wants to plan, review, approve, execute, resume or render a multi-step piece of work with momotron, answer planning questions, insert a research process into a plan, or customize the planning or review process. SKIP for one-off tasks that need no plan.
---
# momotron

Planning, review and execution are all **processes run by the momotron runner**. This skill
does not decide the order of planning steps — the frozen planning workflow does. Your job is
to start or resume, do the one node you are handed, submit, and hand every human decision to
the operator. Everything is recorded inside the bundle folder, which you can copy anywhere.

## Runtime

Every operation goes through the CLI shipped **inside this skill**. Resolve it relative to
this file, never the current directory:

```bash
MOMO="uv run <this-skill-dir>/scripts/momotron.py"   # e.g. ~/.claude/skills/momotron
$MOMO version
```

`uvx --from <checkout-or-git-url> momotron …` is equivalent. Every verb prints one JSON
envelope; branch on its `result` (`ok`, `work-ready`, `blocked-human`, `in-progress`,
`completed`, `failed`, `error`), its `phase` (`planning`, `review`, `product`) and exit
code (0, 10, 11, 12, 1, 2) — never on prose.

## Start or resume

Fresh projects use the graph runtime (`.momotron/plans/<plan>/plan.edn`; see "Graph runtime
plans" below): `$MOMO init`, `$MOMO new <plan>`, edit `plan.edn` with the operator, then
`$MOMO plan start <plan> --actor <operator>` and the planning loop, `$MOMO run <plan> --workspace
<checkout>`, `$MOMO status <plan>`. `$MOMO status` with no plan lists every plan with the engine
that owns it. A legacy YAML bundle (config `engine: yaml` or a pinned `plans_root`) keeps the
YAML engine; everything below in this section and up to "Graph runtime plans" is that engine.
Convert only when the operator asks: `$MOMO convert <bundle> --name <plan>` (loss report, bundle
kept).

```bash
$MOMO init --engine yaml                              # once per legacy project
$MOMO plan start <plan-id> --objective "…" --title "…" --request "<operator's words>" --actor <operator>
$MOMO run <plan-id>
```

Pass the operator's request **verbatim** to `--request` (always literal text; use
`--request-file <path>` to read it from a file). Planning-time checkouts are bound with
`--bind <name>=<path>` on `plan start` or `run` when the planning workflow uses that name
(or it is declared with `--planning-binding <name>`). `plan start` freezes the configured
planning workflow into the bundle; later config changes never alter it. Add
`--authorize-review` **only** when the operator says reviews may start without asking again
(it records their standing authorization). Resuming in any session or machine is the same
`$MOMO run <plan>`; `$MOMO status <plan>` and `$MOMO plan status <plan>` show where it is.

## Dispatch and submit

`run` advances runner-owned steps itself and stops when work needs someone:

- **`work-ready`** with `packet_path`: read the packet and do **only** that node, using
  nothing but the packet and the role prompt it carries (generic roles:
  `agents/worker.md`, `agents/reviewer.md`, `agents/controller.md`). Prefer a sub-agent for
  review nodes so the reviewer does not share the drafter's assumptions. When the packet has a
  `candidate_dir`, edit only that staged copy — never `plan.yaml` directly; the runner
  validates and publishes it. Write only the packet's `write_scope.allowed` destinations. Write the result JSON to `result_path`, then:

  ```bash
  $MOMO submit <plan> --attempt <attempt-id>
  $MOMO run <plan>
  ```

- **`in-progress`**: a background adapter is working; check later with `$MOMO run <plan>`.
- **`blocked-human`**: stop and tell the operator what the envelope's `reason`, `gates`,
  `questions` or `review_handoff` say (next section).
- **`completed`** in phase `product`: the plan is done.

A result is `{"status": "succeeded"|"failed", "summary", "outputs", "artifacts"}`. Report
failure honestly. If you need a decision only the operator can make, set
`outputs.questions` to a list of strings; the node waits and re-runs with the answers.

## Human decisions (never make these yourself)

Relay the decision to the operator and run the command with **their** name as `--actor`. Never
pass `agent`, `controller`, `worker` or your own name.

| Envelope says | Operator command |
| :-- | :-- |
| `questions` | `$MOMO plan answer <plan> --question q1 --text "…" --actor <name>` |
| `gates` | `$MOMO gate <plan> --node <id> --outcome approve --actor <name> --evidence "…"` |
| `review_handoff` | `$MOMO review start <plan> --actor <name>` (or `plan authorize … --evidence "…"`) |
| `planning_status: rejected` / `stopped` | `$MOMO plan revise <plan> --actor <name> --evidence "…"` |
| `planning_status: revision-exhausted` | `$MOMO plan extend <plan> --rounds 1 --actor <name> --evidence "…"` |
| an interrupted or blocked attempt | `$MOMO recover <plan> --attempt <id> --action retry --actor <name> --evidence "…"` |

Scope approval and other planning gates never approve the plan. A rejected review never
starts a revision by itself, and the revision-round budget is extended only by a human.

## Review and Approve

The plan's review process (default `planning-review`) runs against the published candidate.
Only its **designated approval gate** grants product approval:

```bash
$MOMO approve <plan> --actor <name> --evidence "…"
```

Approval binds the exact definition and review-process digests; any later edit makes it
stale. Every published revision gets a fresh review; an old review cannot approve it.

Reviews classify findings as BLOCKING, NONBLOCKING or DEFERRED; only BLOCKING findings
(a demonstrated correctness or safety failure) require revision. When reviews keep adding
verification machinery, simplify, run one fresh review, and if it still cannot pass give the
operator the tradeoff instead of starting another cycle.

## Execute

```bash
$MOMO run <plan> --bind repo=/path/to/checkout [--adapter current|command|acpx]
```

- **current** (default): `run` hands you one packet at a time; do it, submit, run again.
- **command**: each node runs in a fresh harness session (`command_adapter.argv` in config).
- **acpx**: each node runs in a background acpx session; `run` returns `in-progress`. Check
  with `$MOMO adapter status <plan> --attempt <id>`; cancel with `… cancel --actor`.

After the first product claim the definition is **immutable**. To change it:
`$MOMO successor <plan> <new-id>`, then plan or review and approve the successor.

## Progress and supervision (optional)

While doing a node, report progress through the runner (never edit the ledger); a supervisor
may request a checkpoint, shown in `progress show`:

```bash
$MOMO progress emit <plan> --attempt <id> --kind milestone --seq 1 --data '{"name": "parsed"}'
$MOMO progress show <plan> --attempt <id>
$MOMO supervise run <plan> --ticks 1
```

`supervise` only observes, reports and escalates; it never cancels, retries or approves.
`advise` is an optional model advisor that stays rules-only until `advise probe` certifies its
backend. `trial` commands are for the human-authorized live trial; `trial decide` is an
operator decision. A repair successor after a failed acceptance is `successor <plan> <new-id>
--repair`; a third repair needs an operator re-scope.

## Resume after a crash

```bash
$MOMO resume <plan>     # finishes or flags an interrupted publication; never auto-retries attempts
$MOMO run <plan>
```

An attempt interrupted mid-flight blocks its node: confirm with the operator what happened,
then they run `$MOMO recover <plan> --attempt <id> --action retry|fail|accept-with-evidence
--actor <name> --evidence "…"`.

## Manual workflow (no planning process)

Still supported: `$MOMO new <plan-id> --title "…" --objective "…"`, edit `plan.yaml` (shape in
`schemas/plan.schema.json`), `$MOMO freeze <plan>`, `$MOMO validate <plan>`, then
`$MOMO review start <plan> --actor <name>`, `$MOMO run <plan>` and `$MOMO approve <plan> --actor <name> --evidence "…"`.
During planning, record a deliberate manual edit with `$MOMO plan adopt <plan> --actor <name> --evidence "…"`.

## Browser review

`$MOMO render <plan>` builds a top-to-bottom Mermaid dependency overview and one vertical BPMN 2.0
view per process instance. The product overview and product workflow come first; planning,
revision and review detail follow in a secondary section. Subprocesses appear as collapsed shapes
that open their own nested panel (click, Enter or Space; a **Views** list links every panel).
Native SVG nodes retain keyboard/click details, ledger status and comment targets. Each view can
download its Mermaid or BPMN source.

Before the first render on a build machine, provision the optional renderer:

```bash
$MOMO diagrams status
$MOMO diagrams setup                      # reuses installed packages/Chrome; provisions missing dependencies
$MOMO render <plan>
```

Setup pins bpmn-js 18.31.1, Mermaid 12.3.0 and Playwright 1.58.0. Rendering itself is offline and
never downloads dependencies or executes plan scripts. Missing setup produces a specific error;
report it and perform setup rather than substituting an approximate flowchart. The cache is
machine-local and disposable; exported HTML embeds SVG and needs no renderer or network access.
See [diagram rendering](references/diagrams.md) for setup, compatibility and limitations.

These BPMN files are non-executable projections; Momotron's graph and ledger govern readiness,
selected branches and joins. They are not a new process-import format. Human gates remain user
tasks; display-only routing gateways explain outcome selection without creating execution nodes.
A declared outcome with no successor ends in a dashed display-only terminal (for example
"Rejected — operator action required"); it is never a ledger node or comment target.

`$MOMO serve <plan>` serves the HTML on 127.0.0.1; each comment **Save** is written into
`plan.html` on disk. `$MOMO feedback import <plan>` snapshots comments into `reviews/`.

## Customize processes

Put a process bundle in `.momotron/processes/<id>/` (project) or
`~/.config/momotron/processes/<id>/` (user); project overrides user overrides the bundled
catalog, by whole process ID. Planning is composed of named components (`planning-scope`,
`planning-investigate`, `planning-draft`, `planning-review-handoff`); replace one by ID, or
select a different root with config `planning_process` or `plan start --workflow`. A wrapper
must use its own ID. `examples/` in this skill shows both. A replacement review process
must keep a human approval gate (name it with `approval_gate`).

## Optional PIM backend

Everything above uses the default YAML backend. A separate PIM EDN backend exists behind the
`momotron pim …` verbs; use it only when the operator has opted in (`backend: pim`) and the
separately built `pim` binding is available (`momotron pim binding` reports it). Parallel CLI
workers on one PIM workspace each need a distinct `--claimant` or `MOMOTRON_CLAIMANT`. Review,
approval, the `acpx` adapter, progress and supervision are YAML-only. `pim submit` takes the
checks and result location from PIM, not from `packet.json`; editing the packet changes nothing.

## Graph runtime plans (default)

The default for fresh plans. An issue-app plan lives in
`.momotron/plans/<plan>/plan.edn`; each run gets one pim store under `runs/<run-id>/store`.

```bash
$MOMO graph binding                 # installed pim release in use; `supported` must be true
$MOMO graph new <plan>              # plan dir + starting plan.edn (examples/graph-plan)
$MOMO graph validate <plan>         # pim diagnostics; snapshots the valid revision
$MOMO graph start <plan>            # first run: one store, pinned inputs, ready nodes
$MOMO graph resume <plan>           # reopen the latest run's same store (after any restart)
$MOMO graph rerun <plan>            # only with the operator: a fresh run id and store
$MOMO graph list
```

Never start a second run to "continue": resume reopens the same store; a rerun is an explicit
operator decision. A `pim-capabilities-unsupported` error names what the installed pim lacks —
report it; do not work around it. See `docs/graph-runtime.md` in the Momotron repository.

Graph planning is a loop: `$MOMO graph plan-next <plan>`, do the one packet (a reviewer and a
red-team packet are separate roles; never let one see the other), `$MOMO graph plan-submit <plan>
--attempt <id> --result <file>`, repeat. A `revision` request means: edit `plan.edn`, then
`$MOMO graph plan-revise <plan> --dispositions <file>` with a disposition for every finding. A
`blocked-human` intervention is answered only by the operator (`$MOMO graph answer … --actor <name>`).

Completion hooks come from `.momotron/policy.json` and the plan's `:hooks` selections:
`$MOMO graph policy-resolve <plan>`, `$MOMO graph policy-why <plan>` (why each hook exists or was
omitted), `$MOMO graph policy-seal <plan>` after validation. A policy conflict with a `must` rule is
an operator intervention; never drop a sealed hook to get an epic closed.

Execution: `$MOMO graph execute <plan> --workspace <checkout>` prompts the run's named acpx
controller session and returns a receipt at once; it does not drive the run itself. The
controller session is the only execution decision maker: it loops `graph controller-step`, then
`graph dispatch` (prompts the worker session with one attempt packet) or `graph close` (guarded
close) until `completed` or `blocked-human`. As the foreground observer you are neither session:
use `$MOMO graph observe <plan>` (returns immediately: controller state and heartbeat, graph
state, open requests) and relay decision gates and exhausted work to the operator; only the
operator answers (`$MOMO graph answer … --choice approve|reject|retry|stop --actor <name>`).
Then run `execute` again: a new prompt in the same controller session resumes the same
attempts (also after a crash). As the controller or worker, act only from your packet.
When the run is finished, `$MOMO graph publish <plan> --workspace <checkout>` records it
(`result.edn` last); `$MOMO graph inspect <run-dir>` verifies and traces it offline anywhere.
Publishing an unfinished run as `--terminal exception` is the operator's decision.

Process steps of a graph run name a bundled tool (`skills/momotron/tools/registry.json`) or an
agent role. Tool ids, arguments and digests are verified before anything runs; write tools are
idempotent by operation key. As an agent step, answer only from the attempt packet and return
`{"status", "summary", "outputs"}` matching its `accepts` shape; a malformed result fails the attempt.

## Do not

- edit the ledger, other attempts, `processes/`, `planning/` or the live `plan.yaml` /
  `plan-assets/` (only the packet's `write_scope.allowed` paths are writable);
- resolve gates, questions, approvals, review starts or recoveries without the operator;
- rely on conversation memory instead of the bundle.
