---
type: Architecture
okf_spec: MOMOTRON-DOC
description: How momotron is built — one skill tree, frozen process closures, a transactional bundle ledger and a loopback HTML save service.
---
# momotron architecture

Normative statements live in [SPEC.md](../SPEC.md); this document explains the shape and the
reasons. Requirement IDs in parentheses point at the governing clause.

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

The only third-party runtime dependency is PyYAML. No Rust, no `yf`, no beads.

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
bundle never looks outside itself for definitions, which is what makes copying a bundle
copy its semantics.

The **definition digest** covers exactly what decides behaviour: `plan.yaml`, `plan-assets/`
and `processes/`. Ledger state, reviews, comments, logs and `planning/` are excluded so that
recording progress never invalidates approval, while editing a script always does.

## Process graphs (REQ-MOMO-005)

The execution graph is the plan's steps with each `process` step expanded in place. The
subset is deliberately small: start, end, task, subprocess, exclusive gateway and human gate.
Joins are implicit all-required dependencies. Exclusive branching deactivates edges; a node
with no active incoming edge is skipped, which propagates. Cycles are forbidden; the only
repetition is bounded rework of a single task, driven by controller `retry` decisions within
`rework.max_cycles`. This keeps every run finite and every diagram a DAG.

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

**Publication exclusion.** The publish lock alone serializes only publishers, recovery and
`freeze`; other transitions take just the ledger lock. Exclusion therefore lives in the
durable intent: every transition that could approve, claim, review or rewrite the definition
calls `require_no_publication` inside its own transaction and refuses while an intent is
prepared or a conflict is unreconciled. Because the intent is written before any file
changes and survives a crash, exclusion holds through recovery, with no window between
preparation and replacement. Lock order is publish lock before ledger lock, never the reverse.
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

The built-in `rules` controller accepts a result whose status is `succeeded` and whose
acceptance checks pass, retries within budget otherwise, and fails at exhaustion. An agent
controller may be substituted; its output passes the same validation.

## Progress (REQ-MOMO-015)

Repeated heartbeats or a worker saying "tests pass" are not progress. `progress.py` therefore
keeps three clocks: `liveness` (anything reported), `asserted` (worker claims) and `verified`
(evidence the runner produced itself: a hashed artifact inside the attempt's `artifact_dir`, or
the node's own acceptance checks passing at `submit`). A supervisor can then tell "alive but not
advancing" from "advancing". Events live in the ledger under `progress[attempt]` and are written
only through `progress emit`, one transaction each, so ordering, idempotency and concurrency
reuse the ledger lock instead of a second store. Per-attempt sequence numbers make duplicates
no-ops and expose reordering as `progress-gap` rather than silently accepting it. Events sit
outside the definition digest and never touch nodes, decisions or approvals, so a forged or
noisy event cannot complete or approve work. Views stay bounded: heartbeats are counted, and old
events move to immutable blobs linked from `archives`.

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
conversation whose last effect is unknown. Reviewers stay fresh by schema rule.

## Advisory controller (REQ-MOMO-018)

A model can be useful for reading ambiguous progress, but a prompt telling it "you may only
propose" is not a boundary. The advisor is therefore given nothing to misuse: it runs in an empty
temporary directory with a minimal environment and never learns where the repository or ledger is.
Before it is used at all, the runner probes the exact configured backend by asking it to write a
file, run a shell command and launch a worker, and checks whether those effects happened. A missing
effect proves nothing unless the backend finished the probe normally (exit 0, valid output): a
backend that hangs or crashes also leaves no trace, so it stays uncertified; a
backend that does any of them, or was never probed, leaves supervision rules-only. Its output is
data: proposals validated against the current revision and the supervisor lease, applied in one
transaction, recorded with their validation and effect. The most a proposal can do is request a
checkpoint, ask a human, or ask the session group to rotate at its next task. Cancel proposals are
escalations, because cancellation with unknown side effects is a human decision.

## Trial harness and status (REQ-MOMO-019)

The live comparison spends real money and an operator's time, so its accounting cannot live in
a worker's report. The harness records the operator's authorization, every prompt reservation
(taken before the send and never refunded, so an uncertain send stays spent), and per-attempt
active and suspended time in the ledger; the trial manifest is derived from those records, and
the plan's frozen checker compares them with the gate evidence. Human decisions needed inside a
child bundle go through an operator-only verb: a worker can ask, the parent attempt waits, and
an actor string from the worker is not accepted as a human. `status` shows each clock with its
source and age, so a reader can tell a fresh worker claim from evidence the runner produced.
Repair successors are counted along the chain; a third needs an explicit operator re-scope.

## Adapters (REQ-MOMO-008)

`current` hands the packet back to the calling session. `command` runs an argv template
without a shell. `acpx` launches one named session per attempt in the background and records
a receipt before reporting launch. All three consume the same packet and produce the same
result file. Runner-owned planning operations use the internal `builtin` adapter: they are
never dispatched to an agent, and on `resume` a review-candidate attempt stays live while its
review run decides. Herdr is a future adapter.

## HTML (REQ-MOMO-009, REQ-MOMO-010)

`render` emits one self-contained HTML file with an inline SVG per process instance and a
plan-level DAG. With planning state it also draws the planning workflow (round 1) and the
revision workflow (latest revision round), plus a table of rounds, candidate revisions and
questions; the revision loop is shown as rounds, not as an edge. Layout is longest-path layering — simple, deterministic and topology-exact.
A static file cannot rewrite itself, so `serve` provides the write path: loopback only, a
random per-launch token, Origin/Host checks, a size bound, and an optimistic revision on the
embedded comments block. The server acknowledges only after the atomic replace returns.

## Cross-repository bootstrap

This repository was populated by the yoshiko-flow plan `plan-074-james-dixson-b204eb`. That
plan's tracker and beads stay in yoshiko-flow; nothing here depends on them.
