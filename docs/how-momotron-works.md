---
title: How Momotron works
brand: Momotron
version: "0.1.0 · November 2026"
footer: "Momotron · James Dixson · Implementation guide"
source: embed
numbered: true
contentsLabel: How Momotron works
intent: explanatory
audience: Technical team leads and developers who use coding agents and need to understand planning, execution and authority.
status: ready
---
# How Momotron works

Momotron records a plan, its approval and its execution in a folder that a team can inspect and
move. An agent receives a specific task, returns a structured result, and waits for the runner
to check and accept it. The conversation helps the agent work; the folder records what the
system has actually accepted.

That distinction matters when a task spans sessions. A worker may say it finished, a process
may still be alive, and a reviewer may have returned PASS. None of those observations alone
means the plan has advanced. Momotron advances through recorded transitions, with separate
boundaries for worker results, runner checks and human decisions.

This guide describes version 0.1.0. Local tests and independent acceptance passed, but live
provider trials were skipped. Source review also identified implementation gaps, described
where they affect the explanation and collected in the validation report.[^validation]

The process diagrams are Business Process Model and Notation (BPMN) 2.0 models rendered by
bpmn-js. The architecture views use Unified Modeling Language (UML), rendered from Mermaid.
Editable BPMN XML with layout coordinates and Mermaid sources accompany the document. These
are explanatory models: Momotron's runtime supports its own process subset, not BPMN XML import.

## A plan bundle carries both instructions and history {nav="The bundle"}

A **bundle** is the directory for one plan. Its `plan.yaml` defines work, dependencies, checks
and process instances. Context and reference files explain the request. Reviews preserve
findings. The `execution/` directory holds the authoritative ledger, task packets, results and
supporting evidence.

Processes are reusable workflows made from YAML, role instructions and scripts. When Momotron
**freezes** a plan, it copies all the processes that plan needs into the bundle. It records
hashes of those files, so later edits can be detected. A review and approval bind a digest—a
content fingerprint—of the exact candidate definition. Changing a process script changes that
fingerprint even if the task titles stay the same.[^bundle]

Planning has a separate frozen workflow. The workflow tells agents how to create a candidate;
the candidate tells them what product work to perform. Keeping those identities separate lets
planning publish a new candidate without invalidating the planning run that produced it.

```mermaid src="diagrams/bundle-model.mmd" alt="UML domain model showing a plan bundle containing a definition, an optional planning workflow and a ledger; ledger attempts and approvals reference the appropriate content identity." caption="Conceptual UML model. Runs, attempts and approvals are ledger records, not separate Python classes."
```

Copying an existing frozen bundle preserves its definition and recorded history. Machine-local
checkout paths still need rebinding. There is also a current portability limit: drafting a new
candidate resolves its product and review processes from configuration again. A team continuing
custom planning on another machine must retain those process sources.

## Planning produces a candidate before it authorizes work {nav="Planning"}

Imagine a team asking an agent to add an export feature. The default planning workflow first
captures the request and asks for scope approval. Investigation gathers constraints. A drafting
worker then edits an attempt-local candidate, rather than the active plan definition. The
runner validates that candidate and publishes a numbered revision for review.

The review can identify a blocking problem, retain a nonblocking improvement, or defer a check
to a named later activity. A revision request starts a new revision round when the budget allows.
Each round has an acyclic process graph; the lifecycle can create another round without placing
a loop inside that graph. A human rejection, exhausted budget or recovery conflict requires an
operator decision.

```bpmn src="diagrams/planning-lifecycle.bpmn" alt="Planning proceeds from scope approval through investigation, staged drafting and publication to independent review. A blocking finding ends this round with a revision request; a passing review reaches the operator's approval decision before execution." caption="BPMN 2.0 overview. User tasks mark operator decisions and service tasks mark runner operations. A revision request ends this round; a new lifecycle round is separate. Scope rejection, review-start authorization and recovery paths are omitted."
```

Scope approval permits the planning process to continue. Permission to start reviews permits
reviews to run. Product execution requires approval at the review process's designated human
gate. These decisions have different consequences, even when the same person makes all of them.

Projects can replace a whole process by ID or compose a wrapper from existing components.
Configuration chooses sources before freezing; it does not patch a running workflow. For now,
custom planning should keep staging, publication and review on an unavoidable path. Validation
checks that the required ancestor exists, but does not prove it executes on every branch.[^planning]

## The caller drives execution through explicit transitions {nav="Execution"}

`momotron run` advances automatic steps until work needs a worker, an adapter or a human. It is
a command invocation, not an installed scheduler. When it returns, something else must perform
the action it requested and call the runner again.

With the default **current** adapter, the caller receives a task packet, does the work, writes
a typed result and submits it. A packet identifies the task, inputs, role, allowed write scope
and output locations. With **acpx**, a background agent session performs the task; a later runner
invocation collects the result. The **command** adapter executes a configured command without
a shell.

```mermaid src="diagrams/attempt-sequence.mmd" alt="UML sequence showing the ledger persisting a claim before worker dispatch, then the runner checking a typed result and applying a decision before advancing." caption="One successful attempt. Human gates, retries and recovery are separate branches. The caller must continue the loop when an adapter returns control."
```

Submission and acceptance are separate. Submission records the result and check evidence;
the task can then sit in `awaiting-decision`. A controller proposes acceptance, retry or failure,
and the runner validates that proposal. Failed checks cannot be bypassed by a worker's success
message. Retry exhaustion blocks for human recovery instead of silently repeating the task.

This explains an otherwise confusing status: the background session can be healthy while the
plan waits for its next runner invocation. The useful completion signal is the product run's
ledger status, not process liveness.[^runner]

## Approval and recovery preserve the meaning of accepted work {nav="Authority"}

Approval refers to exact content. The first product claim locks the definition for that
execution. A later change belongs in a successor bundle, which keeps references to predecessor
history and obtains its own review and approval. Failed acceptance remains visible in the
original record.

Publication needs additional care because it replaces multiple definition members. Momotron
records a prepared intent and preserves old and new copies before installing a candidate.
Recovery can recognize a completed installation, finish a consistent partial installation, or
stop on conflicting content for human reconciliation. Cancellation of planning also cancels
its bound active review, preventing that old review from approving a canceled lifecycle.

These protections do not make external actions exactly-once. If a worker might have sent a
request before interruption, restarting it could repeat the effect. Momotron blocks ambiguous
attempts until a human records how to recover. A separate known race remains in `freeze`:
it does not hold the ledger lock continuously while checking whether execution has locked the
definition and replacing the frozen process files. Operators should not freeze a plan while
another invocation claims a task or records a gate decision.[^planning]

Human authority is also an operating convention. The CLI records an actor name and evidence;
it does not authenticate that identity. The calling harness must act on actual operator
instructions. A process with local write access is outside any promise of hostile-worker
isolation.

## Progress helps supervision without granting it execution power {nav="Supervision"}

A heartbeat says the worker reported something. A milestone says the worker claims progress.
A verified artifact hash says the runner observed particular bytes. Passing acceptance checks
provide another kind of runner-produced evidence. Momotron keeps these observations separate
so that a reader can distinguish activity from checked work.

The foreground supervisor uses the timing of these observations to report health. Missing telemetry can mean
`unknown`; it does not automatically mean a stalled worker. A healthy report may rely on recent
worker assertions, so it does not prove that the task is correct. The supervisor can request a
checkpoint or escalate to a person. It cannot claim work, dispatch a replacement, retry an
ambiguous action or approve a plan.

An optional advisor is a separate invocation that proposes limited actions. Its proposals
must match the current ledger revision and supervisor lease. Requests to cancel become human
escalations; accepted rotation requests wait until the next task dispatch.

```bpmn src="diagrams/supervision-flow.bpmn" alt="Progress produces a health report. The optional advisor requires a successful probe with valid output and no tested effects. Validated proposals record checkpoint or rotation requests, or escalate to the operator." caption="BPMN 2.0 view of the separately invoked advice path. A failed probe leaves rules-only supervision. The permitted-action branches show checkpoint, rotation and escalation; wait and rejected proposals are omitted. Nothing here grants dispatch authority."
```

The advisor's capability probe tests whether restrictions prevent selected operations. It must
finish successfully, produce valid output and leave the designated test resources (“canaries”)
unchanged. A timeout or crash does not show that an operation was denied. Even a passing probe
covers only those attempted operations. The backend is an ordinary subprocess, not an
operating-system sandbox; it needs independently restricted tools. Worker event text can also
carry paths despite credential-pattern redaction.[^supervision]

## Session reuse keeps context subordinate to the ledger {nav="Sessions"}

The acpx adapter defaults to a fresh session per attempt. A task can opt into reuse by group and role.
A bounded group rotates after a configured number of tasks, and can also use reported context
usage when that measurement exists. Unknown token usage cannot trigger a token-based rotation.

A new generation receives a handoff assembled from ledger decisions, checks and artifact
hashes. It still gets a new task packet and must return a new result. Reuse changes available
conversation context; it does not merge task acceptance or turn conversation memory into
execution authority. Rotation happens at a new dispatch, not halfway through a running turn.

Review runs and independent steps use fresh acpx sessions. The current adapter uses the
caller's conversation, so the harness must arrange an independent reviewer itself. A known
handoff limitation remains: comparisons use inline verified events and do not consult archived
proof records.[^supervision]

## Local acceptance and live evaluation answer different questions {nav="Validation"}

The completed implementation passed 390 local tests and independent final acceptance. Those
tests include installation into a disposable project and running the installed copy. They
exercise deterministic behavior and test backends; they do not establish that a particular live
model improves planning quality or that persistent sessions reduce cost.

The repository's supervised live-evaluation process separates authorization, evaluation and
rollout. Rejecting authorization skips both evaluation and rollout, which is what the operator
chose for this execution. An accepted evaluation report can honestly contain FAIL or
INCONCLUSIVE. Acceptance means its evidence met the reporting contract; adoption is another
decision.

The trial API provides durable budgets, prompt reservations and decision records. The evaluator
still has to reserve budget before each model request, account for active and suspended time,
and apply gate decisions to child workflows. The bookkeeping API does not automatically intercept adapter dispatch or
pause a child workflow. Live trials, power-loss behavior and the remaining conformance gaps
therefore stay outside the local acceptance claim.[^validation]

## Installation determines how an agent finds Momotron {nav="Using it"}

The source checkout, the agent skill and the CLI are separate installation choices. `uv sync`
creates an editable CLI in a checkout's `.venv`. A skills installer registers the self-contained
skill in the selected agent's project or user scope. A user-wide CLI can be installed separately
with `uv tool`. Running `momotron init` creates project configuration; it does not register the
skill with an agent.

For a team beginning with a checkout, `uv run momotron version` verifies the CLI entry point.
The README then provides the planning and manual workflows. Use `status` to inspect state,
`run` to advance it, and `resume` when an interruption needs reconciliation. After a planning
startup error, inspect `plan status` before retrying: the lifecycle may already have been created.

The bundle's ledger tells the next caller what has been accepted and what action is still
needed. The calling harness supplies the workers and respects the human boundaries. That
separation is what lets a later session continue the work without treating the earlier
conversation as the record of truth.

## Notes {-}

[^bundle]: Implementation: [bundle.py](https://github.com/dixson3/momotron/blob/fdd17684bc7bfa3f11b780368e3fecfb3ae65fa1/skills/momotron/scripts/momotron_lib/bundle.py) and [ledger.py](https://github.com/dixson3/momotron/blob/fdd17684bc7bfa3f11b780368e3fecfb3ae65fa1/skills/momotron/scripts/momotron_lib/ledger.py). The UML model describes stored concepts rather than Python class declarations.

[^planning]: Implementation: [planning.py](https://github.com/dixson3/momotron/blob/fdd17684bc7bfa3f11b780368e3fecfb3ae65fa1/skills/momotron/scripts/momotron_lib/planning.py) and [graph.py](https://github.com/dixson3/momotron/blob/fdd17684bc7bfa3f11b780368e3fecfb3ae65fa1/skills/momotron/scripts/momotron_lib/graph.py). The reconciliation report distinguishes observed behavior, static risks and unmet requirements.

[^runner]: Implementation: [runner.py](https://github.com/dixson3/momotron/blob/fdd17684bc7bfa3f11b780368e3fecfb3ae65fa1/skills/momotron/scripts/momotron_lib/runner.py) and [adapters_ext.py](https://github.com/dixson3/momotron/blob/fdd17684bc7bfa3f11b780368e3fecfb3ae65fa1/skills/momotron/scripts/momotron_lib/adapters_ext.py). The sequence diagram condenses the caller's repeated invocations.

[^supervision]: Implementation: [progress.py](https://github.com/dixson3/momotron/blob/fdd17684bc7bfa3f11b780368e3fecfb3ae65fa1/skills/momotron/scripts/momotron_lib/progress.py), [supervisor.py](https://github.com/dixson3/momotron/blob/fdd17684bc7bfa3f11b780368e3fecfb3ae65fa1/skills/momotron/scripts/momotron_lib/supervisor.py), [sessions.py](https://github.com/dixson3/momotron/blob/fdd17684bc7bfa3f11b780368e3fecfb3ae65fa1/skills/momotron/scripts/momotron_lib/sessions.py) and [advisor.py](https://github.com/dixson3/momotron/blob/fdd17684bc7bfa3f11b780368e3fecfb3ae65fa1/skills/momotron/scripts/momotron_lib/advisor.py).

[^validation]: [Current validation and implementation limits](validation/current-state.md), including links to accepted execution results and the skipped live-trial record. [trial.py](https://github.com/dixson3/momotron/blob/fdd17684bc7bfa3f11b780368e3fecfb3ae65fa1/skills/momotron/scripts/momotron_lib/trial.py) implements the accounting API. These are local implementation findings, not claims about all providers.
