---
type: Architecture
okf_spec: MOMOTRON-DOC
description: How momotron is built — one skill tree, frozen process closures, a transactional bundle ledger and a loopback HTML save service.
---
# momotron architecture

Normative statements live in [SPEC.md](../SPEC.md); this document explains the shape and the
reasons. Requirement IDs in parentheses point at the governing clause. The
[explanatory narrative](how-momotron-works.md) adds BPMN 2.0 documentation models and UML diagrams.
[Current validation](validation/current-state.md) distinguishes tested behavior from known
conformance gaps; a requirement in the SPEC is not by itself evidence of enforcement.

## Distribution (REQ-MOMO-002)

Everything that runs lives under `skills/momotron/`:

```text
skills/momotron/
  SKILL.md                 thin agent guide: start/resume, dispatch, submit, human handoff
  agents/                  generic role prompts (worker, controller, reviewer)
  scripts/momotron.py      PEP 723 entry script (uv run)
  scripts/momotron_lib/    the implementation package
  schemas/                 exported JSON Schemas (documentation; validation is in code)
  templates/               bundle templates
  processes/               built-in catalog: planning components, planning-review, research
  examples/                override and wrapper examples (not discovered as a catalog)
  assets/                  render CSS/JS
```

The Vercel `skills` installer copies only the selected skill directory, so nothing may live
outside it. The root `pyproject.toml` packages `skills/momotron/scripts/momotron_lib` (with its
data) as the `momotron` distribution, so `uvx --from <checkout> momotron` runs the same code.
The package locates catalog, templates and assets relative to its own `__file__`; when
installed as a wheel those data directories are force-included inside the package.

The execution CLI's only third-party runtime dependency is PyYAML. Optional native diagram
building uses separately provisioned Mermaid, bpmn-js, Playwright and a browser. No Rust, no
`yf`, no beads.

Skill discovery and Python installation are independent. `uv sync` installs an editable CLI
into the checkout's `.venv`; it does not register the skill with an agent. The skills installer
chooses project or user scope for the selected agent; `uv tool install` provides a user-wide
CLI separately. `init` creates project configuration and bundle storage, not a skill install.

## Configuration (REQ-MOMO-003)

Four tiers merge in order: built-in → user → project → CLI. Scalars take the highest tier;
`processes` entries replace by ID so a project can swap `planning-review` — or any planning
component — wholesale. There is deliberately no inheritance or graph patching: extension is
composition (a wrapper with its own ID that references bases as subprocesses) plus whole-process
replacement through the existing precedence. Every
resolved value keeps its provenance tier so `config show` can explain itself. The cache
directory is disposable by contract — nothing authoritative is ever written there.

## Bundles and freezing (REQ-MOMO-004)

A plan bundle is an OKF folder. `plan.yaml` is the definition; narrative lives beside it.
`freeze` resolves each referenced process through config, copies its whole closure into the
bundle's `processes/` and pins per-file digests in `processes/closure.yaml`. From then on the
bundle never looks outside itself when loading that frozen definition. New staged candidates
are different: `validate_stage` currently calls `freeze_into` against current configuration
again. Continued drafting or revision may therefore need the original custom process sources,
even though the separately frozen planning workflow is portable.

The **definition digest** covers exactly what decides behaviour: `plan.yaml`, `plan-assets/`
and `processes/`. Ledger state, reviews, comments, logs and `planning/` are excluded so that
recording progress never invalidates approval, while editing a script always does.

## Process graphs (REQ-MOMO-005)

The execution graph is the plan's steps with each `process` step expanded in place. The
subset is deliberately small: start, end, task, subprocess, exclusive gateway and human gate.
Joins are implicit all-required dependencies. Exclusive branching deactivates edges; a node
with no active incoming edge is skipped, which propagates. Cycles are forbidden; the only
repetition is bounded rework of a single task, driven by controller `retry` decisions within
`rework.max_cycles`. Each run is acyclic and retry-bounded. Normal coordination follows
declaration order; the low-level claim API can claim different ready nodes concurrently.
Neither acyclicity nor a retry budget bounds a human wait or guarantees termination of an
external command.

## Planning execution (REQ-MOMO-014)

Planning used to be a sequence written in SKILL.md. It is now a process the runner executes,
which gives it the same packets, durable attempts, recovery, adapters and human gates as
review and product work, and makes its order configurable.

The difficulty is identity. Review and product runs bind the **definition digest**, and the
definition is exactly what planning edits. Two identities are therefore kept apart:

- the **planning workflow** — the processes that do the planning — is frozen at `plan start`
  into `planning/workflow/` with its own closure and digest. Planning runs bind that digest.
  `planning/` is outside the definition digest, so publishing a candidate never invalidates
  planning attempts, and config or catalog changes never reach an in-flight workflow;
- the **candidate** — `plan.yaml`, `plan-assets/`, `processes/` — has numbered revisions
  recorded in `state.planning.candidate_history`, each with its digest and provenance.

```text
plan start ─▶ round 1 (planning process, nodes planning/…)
   scope ─▶ [scope gate] ─▶ investigate/research ─▶ draft (stage) ─▶ publish ─▶ review-candidate
                                                                                   │
            ┌──────────────────────────────────────────────────────────────────────┘
            ▼ outcome of the bound review run
   approved ─▶ planning ends; approval was recorded by the review's designated gate
   revision-requested ─▶ round n+1 = new run of the revision process (revision/…), if budget
   rejected | stopped | revision-exhausted ─▶ wait for a human (plan revise / plan extend)
```

Each round is a separate acyclic run; repetition lives in the ledger (`rounds[]` and a
budget), never in a graph back-edge, so every diagram stays a DAG.

**Candidate publication.** Agents never write the definition. A `candidate: stage` node gets a
copy under its attempt directory; on submit the runner freezes and validates that copy and
records its digest and base revision. The runner-owned `publish-candidate` node is the only
writer: under an outer publish lock and the ledger lock it refuses a stage drafted from an
older revision (`stale-candidate`) or a definition edited outside the lifecycle
(`definition-drift`), writes `new/` and `old/` copies plus a prepared intent, replaces each
member by rename, and commits the next revision. Recovery uses the copies: committed if the
disk already matches, rolled forward if every member is either old or new, and otherwise a
conflict that blocks for a human — the conservative choice, because a half-applied
definition whose provenance is unclear must not be reviewed.

**Publication exclusion.** Publication uses an outer publish lock and a durable intent; other
transitions use ledger transactions to check pending intent or unreconciled conflict. This
protects approve, claim, review and lifecycle mutations while a publication is pending. The
intent precedes member replacement and survives a crash. Lock order is publish lock before
ledger lock, never the reverse.

**Known exclusion gap:** `freeze` holds the publish lock but only reads the ledger before
replacing the closure. It does not hold the ledger lock across that check and replacement, so
static review identifies a race with a first product claim. Do not run `freeze` concurrently
with execution transitions. This remains a gap against REQ-MOMO-014.c1, not a weaker contract.
The intent stores per-member old/new digests, so recovery judges `.pubtmp`/`.pubold`
intermediates and damaged copies against recorded values rather than trusting the copies.
`plan.yaml` is swapped by a single atomic rename so the bundle identity stays readable at every
crash point. Cancelling planning cancels its bound review, so a cancelled lifecycle cannot
still be approved through a review it started.

**Adapter session identity.** Identities are kept distinct: bundle (ledger `bundle_uid` plus
location), run/node/attempt (ledger), group and generation (session-sharing unit; under the
default `fresh-per-attempt` policy the group is the attempt and the generation is 1), acpx
session name (derived by hashing those), and the acpx record, ACP session and native session
IDs, which are observed after creation and recorded rather than assumed. Cancellation and
status compare the live ACP session ID with the recorded one, so a name reused by a different
session is never cancelled. Process signals follow the same rule: a pid is signalled only when
the receipt's host is this host and the process still matches the fingerprint (group leader,
start time) recorded at launch, because a bare pid can be reused by an unrelated process. When
ownership cannot be verified the safe outcome is not signalling and reporting liveness as
unknown. A bundle moved to another machine has a different location and
host: it gets new session names and its old pids are not treated as live, so continuing
requires an explicit checkpoint or successor policy, not a same-session claim. Model and
config selection is acknowledged by re-reading the session, never inferred from a successful
`set` exit code.

**Planning inputs and write scope.** Planning bindings are derived from the frozen planning and
revision workflows (`executor.cwd` names) plus explicit `--planning-binding` declarations, so a
bound investigator can run before any product plan exists; the ledger stores one location per
logical name and a path absent on the current machine fails `binding-stale` instead of being
guessed. `--request` is literal text, so a long paragraph is never probed as a filename. Every
packet carries one `write_scope` (allowed destinations plus protected paths); the packet
instructions, the rendered `permissions` text and the command/acpx outer prompt are all
rendered from it, which removes the earlier contradiction between "never edit execution/" and
"edit candidate_dir".

**Review handoff.** `review-candidate` starts a review run bound to the published candidate
and blocks the planning attempt until that run ends; reconciliation (run on every `run` loop
and inside each mutation) copies the outcome back. Starting a review is an operator decision:
the runner does it only with a recorded human authorization; otherwise a human runs `review
start`, which binds to the waiting node. The runner never invents an actor.

**Proportionate review.** Red-team and reviewer roles classify findings as BLOCKING,
NONBLOCKING or DEFERRED, and only BLOCKING findings route `revise`. This came from a repair
plan whose definition reviews each found a new edge in evidence-checking scripts that earlier
reviews had requested: every round hardened review-introduced machinery instead of the repair.
The rule asks reviewers to demonstrate a failure, weigh cost against independent checks (tests,
a fresh acceptance reviewer, human gates) and stop for the operator after one fresh review of a
simplification. Safety failures still block.

**Approval authority.** Previously any executed `approve` gate in a completed review counted.
Now only the review process's designated gate does, so a planning scope gate — or a triage
gate inside a review — can never authorize product work. The review run's status separates
`rejected` (a human said no) from `revision-required` (the review asked for changes), because
the two lead to different actions.

**Questions.** Open questions are ledger records tied to an attempt. They block the node
(the controller cannot accept around them) until a human answers; answers then appear in
every planning and review packet, so dependent nodes see them.

**Compatibility.** The manual `new` → `freeze` → `review start` → `approve` path is unchanged
and creates no planning state. Ledgers from before planning (schema 1) are upgraded on read by
adding an empty `planning` slot; their approvals are not reinterpreted. A legacy review
process with several root approve gates must name `approval_gate` before it can be frozen
again; an already-frozen closure keeps working when exactly one root gate offers `approve`, and
fails closed (cannot record approval) when the designation is ambiguous.

## Ledger (REQ-MOMO-006)

`execution/state.json` is the single mutable authority. Writes are serialized with an
`fcntl` lock and an optional expected-revision check, then committed via temp file + fsync +
`os.replace` + directory fsync. Packets and results are content-addressed immutable files.
Recovery is conservative: a `running` attempt found at `resume` is interrupted and blocks its
node until a human records what happened, because exactly-once external side effects are not
achievable.

## Runner (REQ-MOMO-007)

The runner is the only ledger mutator. Workers produce typed results; a controller produces a
typed decision; the runner validates both against the graph, the digest and the budgets. Three
phases share the machinery: **planning runs** (before approval, executing the frozen planning
workflow), the **review run** (only before approval, executes the frozen review process
against the current candidate digest) and the **product run** (only after a current approval).
Precedence is product, then an active review, then the active planning round, so planning and
product work never overlap. Graphs are built lazily per run, so a bootstrap bundle without a
product closure can plan. The first product claim locks the digest; later edits fail closed
and require a successor bundle.

The built-in `rules` controller proposes acceptance for successful results with passing
checks, otherwise retry. The runner enforces the retry budget; exhaustion blocks the node for
human recovery. An explicit controller `fail` is a different transition. An agent controller
may be substituted; its output passes the same validation.

`run` is a foreground coordination invocation, not a daemon. It advances automatic steps and
returns at work-ready, in-progress or a human boundary. The caller must submit current-adapter
work and invoke `run` again, or invoke it later to collect an acpx result. A submitted result
can remain `awaiting-decision`; an adapter's live process does not apply that transition by
itself. No scheduler is installed with the CLI.

## Progress (REQ-MOMO-015)

Repeated heartbeats or a worker saying "tests pass" are not progress. `progress.py` therefore
keeps three clocks: `liveness` (anything reported), `asserted` (worker claims) and `verified`
(evidence the runner produced itself: a hashed artifact inside the attempt's `artifact_dir`, or
the node's own acceptance checks passing at `submit`). A supervisor can then tell "alive but not
advancing" from "advancing". Hashing establishes observed bytes, not their correctness; task
acceptance still needs submission, checks and a controller decision. Events live under
`progress[attempt]`: worker events enter through `progress emit`, and `submit` adds runner
check evidence. Both use the ledger lock instead of a second store. Per-attempt sequence numbers make duplicates
no-ops and expose reordering as `progress-gap` rather than silently accepting it. Events sit
outside the definition digest and never touch nodes, decisions or approvals, so a forged or
noisy event cannot complete or approve work. Views stay bounded: heartbeats are counted, and old
events move to immutable blobs linked from `archives`. Replay lookup currently considers only
inline events and the most recent 200 event IDs, and counted heartbeats have no inline replay
record. That falls short of the broader idempotency requirement.

## Supervision (REQ-MOMO-016)

The supervisor is an observer with fenced bookkeeping, not a second controller. It runs only when
an operator starts it in the foreground, for a bounded number of ticks, so nothing keeps acting
after the operator walks away. Health comes from the progress clocks: elapsed time since asserted
or verified progress decides healthy/quiet/stalled, but a stall is declared only while the worker
keeps reporting liveness; silence, a dead process or a suspect clock is `unknown`, because absent
telemetry is not evidence. One lease with a fencing token means two supervisors cannot both
record, and a supervisor that died and came back cannot apply a stale decision. Its only effects
are reports, checkpoint requests the worker can read, and escalations to a human; it never
claims, dispatches, cancels or retries, so it cannot duplicate a dispatch or repeat an ambiguous
effect.

## Session policies (REQ-MOMO-017)

Session reuse is a measured option, not a cure: the predecessor implementation already ran in
one long session and still repeatedly reoriented. So reuse is opt-in per step and frozen with the
definition, and the bounded policy always has a task-count limit, because token usage is often
unreported. The conversation is treated as a cache: every attempt still gets its own packet,
result and checks, and a new generation starts from a handoff the runner builds from the ledger
(decisions, checks, artifact hashes), not from what the previous session remembers. Rotation
happens only when a new task is dispatched, so no running turn is cut off. A missing, replaced or
relocated session is never presented as the same session; the runner starts a new generation.
A group containing an interrupted attempt waits for human recovery rather than reusing a
conversation whose last effect is unknown. acpx review runs and independent steps select fresh
sessions. The `current` adapter uses the caller's conversation, so the harness must arrange a
fresh reviewer; `command` isolation depends on its configured command. Handoff hash comparisons
currently consult inline progress events, not archived proof records; this is a known gap.

## Advisory controller (REQ-MOMO-018)

The advisor is invoked separately with `advise run`; `supervise run` does not call it
implicitly. It receives a compact event packet and runs as an ordinary subprocess in a temporary
working directory with a reduced environment, including `HOME` and `PATH`. This reduces incidental
context, but provides no operating-system filesystem or process sandbox. Worker event text can
still contain paths; redaction currently targets credential patterns rather than all paths.

Before advice is enabled, `advise probe` asks the configured backend to write a file, run a shell
command and launch a worker, then inspects the requested canaries. A missing effect proves nothing
unless the backend finished normally with valid output: timeout, crash, missing output or
malformed output leaves it uncertified. Certification applies only to the attempted operations
and the recorded argv/environment-name fingerprint. It does not prove general confinement or
pin executable contents and environment values. Use a trusted backend with independently
restricted tools; absence of a usable probe leaves rules-only supervision.

Advisor output is data: proposals validated against the current revision and the supervisor lease,
applied in one transaction, recorded with validation and effect. The most a proposal can do is
request a checkpoint, ask a human, or request session rotation at the next dispatch. Cancel
proposals escalate to a human; they do not signal a worker. The call budget is reserved before
invocation, but a source-level concurrent-counter gap remains documented in the validation report.

## Trial harness and status (REQ-MOMO-019)

`trial.py` records operator authorization, never-refunded prompt reservations, active/suspended
time segments and child-decision records in the ledger. The evaluator must call these APIs before
sending prompts and around waits: ordinary adapter dispatch does not reserve a trial prompt.
`trial request` records a pending child decision; it does not itself suspend execution.
`trial decide` compares supplied and requested digests and records a response; it does not load the
child's current definition, apply its gate or resume its worker. The caller must perform those
steps. Actor-name checks record the harness's authorization convention, not authenticated identity.

The repository's frozen `supervised-live` process separates authorization, evidence evaluation
and human rollout. It is a plan asset, not part of the installed process catalog. Rejecting live
authorization skips evaluation and rollout. Accepted evidence can honestly report FAIL or
INCONCLUSIVE; it does not imply the experiment succeeded or authorize adoption. The final local
execution skipped this process's live trial. `status` labels evidence sources and ages. Repair
successors are counted along the chain; a third requires explicit operator re-scope.

## Adapters (REQ-MOMO-008)

`current` hands the packet back to the calling session. `command` runs an argv template
without a shell. `acpx` defaults to a fresh named session per attempt and can opt into group/role
reuse; its dispatch runs in the background and records a receipt before reporting launch. All
three consume the same packet and produce the same
result file. Runner-owned planning operations use the internal `builtin` adapter: they are
never dispatched to an agent, and on `resume` a review-candidate attempt stays live while its
review run decides. Herdr is a future adapter.

## HTML (REQ-MOMO-009, REQ-MOMO-010)

`render` builds a top-to-bottom Mermaid dependency overview and bpmn-js SVGs of the product,
planning, revision and review graphs; product content comes first. Revision rounds remain
separate runs. `diagram_sources.py` generates controlled Mermaid IDs. `diagram_views.py`
recovers the process-instance hierarchy from the expanded graph (canonical ID prefixes checked
against node source metadata and frozen definitions) and emits one vertical BPMN view per
instance, with deterministic DI coordinates and child instances collapsed into linked
subprocess shapes. The graph itself is unchanged. Human gates are user tasks; exclusive
gateways appear only where several outcome paths are displayed, and declared outcomes without a
successor end in display-only terminals. None of these add execution nodes. These models are
non-executable projections, and Momotron remains authoritative for selected-path joins.

`diagrams setup` provisions the optional, self-contained backend adapted from slidetool. It
reuses exact compatible npm packages and installed Chrome, otherwise installing pinned private
dependencies. Rendering invokes the provisioned backend offline, with network requests blocked;
it never executes bundle scripts or downloads dependencies. Raw SVGs are cached by source and
renderer identity. `diagrams.py` rejects active/external SVG content, namespaces IDs and fragment
references, and annotates native nodes/edges with canonical IDs and fresh ledger status. Both
views retain click/keyboard details and comment targets. Native sources are embedded for download;
no Mermaid/bpmn-js runtime is needed by the reader. bpmn.io attribution stays visible.

A static file cannot rewrite itself, so `serve` provides the write path: loopback only, a
random per-launch token, Origin/Host checks, a size bound, and an optimistic revision on the
embedded comments block. The server acknowledges only after the atomic replace returns.
Rendering errors leave the existing HTML and comments in place. Moving a bundle does not
require a renderer to read its HTML; rebuilding on a new machine requires setup there.

## Cross-repository bootstrap

This repository was populated by the yoshiko-flow plan `plan-074-james-dixson-b204eb`. That
plan's tracker and beads stay in yoshiko-flow; nothing here depends on them.
