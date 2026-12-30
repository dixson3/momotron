---
type: Architecture
okf_spec: MOMOTRON-DOC
description: Architecture decisions for graph planning, execution and review in Momotron.
---
# Momotron architecture decisions

Momotron runs EDN graph plans in per-run PIM stores. The [graph runtime guide](graph-runtime.md) describes the CLI and on-disk layout.

## ADR-001 · Trace behavior to executable evidence

Requirements: REQ-MOMO-001, REQ-MOMO-012, REQ-MOMO-013

Tests associate requirements with `req(...)` markers. The requirements matrix maps IDs to test modules. Installation tests exercise the skill and wheel. The graph lifecycle tests exercise planning and execution against a native PIM binding. A handoff records the revision, environment, commands, results and skipped checks. A fake worker can verify the dispatch contract and recovery without certifying a live provider.

## ADR-002 · Package the CLI and skill resources together

Requirements: REQ-MOMO-002, REQ-MOMO-011

The skill copy and wheel ship the same runtime, EDN process definitions, roles, tool registry and review assets. Resource discovery begins at the installed module. Skill registration, CLI installation, project initialization and provisioning the native PIM binding are separate operations.

## ADR-003 · Pin the inputs of each run

Requirements: REQ-MOMO-003, REQ-MOMO-004

Plan sources live in the selected project’s `plans_root`, which defaults to `.momotron/plans`. The state base is derived from the canonical source directory. Default sources keep state alongside `plan.edn`, and custom sources keep it under `.momotron/state/`. Validation snapshots the EDN definition by semantic digest. A run pins its revision, invoked and bundled processes, selected guidance and tool digests in an inputs manifest. PIM mounts each pinned definition in the run store. Revised validated definitions receive distinct mount names. Resume opens the recorded store. An explicit rerun creates another store.

## ADR-004 · Let graph dependencies determine readiness

Requirements: REQ-MOMO-005

PIM validates the plan and computes dependencies, containment and process occurrence readiness. Momotron schedules ready work and applies its decision gates before dispatch or close. A plan-level decision task remains open after rejection, so its direct and transitive dependents stay blocked across resume. Independent branches can proceed.

## ADR-005 · Persist attempts and results before acknowledging them

Requirements: REQ-MOMO-006, REQ-MOMO-007

PIM assigns an attempt to a claimed occurrence before dispatch. A clean claim with proof that no prompt started can receive its first launch. A timely completion can still be validated after the deadline. The original deadline survives interruption. Wait for live writers, including a surviving dispatch. For a supervised reply, the receiver matches the original launch, packet and attempt, checks timely completion and writer release, and validates the contract and declared bytes. A reply file or process exit alone cannot authorize submission. Missing proof, changed digests and uncertain tool effects park the attempt for operator inspection. Preserve edits and receipts. A recheck of restored bytes needs independent evidence and operator authorization.

Momotron records the formatted outcome and digest in `pending.json` before submitting to PIM, then writes `ack.json`. If the acknowledgement is lost, explicit execution of the same eligible run settles that pending digest. PIM acknowledges an identical accepted outcome and rejects a conflict. An external side effect may already have happened. Inspect its destination before considering another attempt. Consumed dispatch and close decisions can be refused. `resume` reopens the pinned store and checks its identity. Explicit execution settles pending submissions. Reopening leaves the control generation and hard stop in place. See [Prompt timeouts and recovery](graph-runtime.md#prompt-timeouts-and-recovery).

## ADR-006 · Bind review to an identifiable plan revision

Requirements: REQ-MOMO-004, REQ-MOMO-007, REQ-MOMO-014

Planning hands out attempt-specific review packets. Reviewer and red-team roles work independently. A revision request requires dispositions for its findings. Policy resolution and sealing are tied to the validated revision and execution mount. Human interventions carry their request identity and generation. `--actor` records the operator name supplied by the caller. Authentication belongs to the invoking environment.

Review guidance distinguishes `BLOCKING`, `NONBLOCKING` and `DEFERRED` findings. A blocking finding identifies the consequence, evidence and minimum fix.

## ADR-007 · Pin the controller protocol and scope sessions to a run

Requirements: REQ-MOMO-008, REQ-MOMO-017

First execution pins mode and protocol version 1 in controller state and a launch receipt. Fresh runs default to native. The detached Python controller requests each bounded decision from the graph and uses the worker session only for a dispatch. Agent mode assigns the same decisions to a named controller session through a pinned prompt packet. A historical two-session prompt identifies agent mode even if it predates explicit budgets. Inconsistent pins and mode changes stop before launch. Momorun explicitly selects agent mode and reuses the saved Sol model for both sessions.

Both modes share guarded closes and the [attempt protocol](graph-runtime.md#prompt-timeouts-and-recovery). An independent waiter records completion for new synchronous prompts. Caller timeout can leave both the worker and the controller live. Match the original project, store, run, canonical workspace, mode, adapter and model before an authorized relaunch.

## ADR-008 · Fence the controller and expose observation separately

Requirements: REQ-MOMO-015, REQ-MOMO-016, REQ-MOMO-018

The run control generation fences stopped launches. A controller lease binds an owner to a fencing token. A replacement receives a new token. The runtime checks ownership and expiry at mutation boundaries. The native launch receipt and the agent turn grant identify the permitted caller. The runtime checks launch, turn and lease again under the guard before committing. An intervention has a separate generation for the operator decision. Use the open request’s `request_id`, `generation`, `options` and the operator’s name. Exit 11 can report a rejected gate, recovery hold or uncertain verification. Check `graph observe` and the agent’s `observe.interventions` field. Filter `graph interventions` history by `status: open`. Relay only the operator’s choice for a current request with its ID, exact generation, listed option and actor. A wait without a valid request calls for inspection.

Agent verbs verify a private per-launch grant at acquisition. The runtime binds a native child to its startup receipt. The mutation guard checks the current launch, owner, lease token and expiry under exclusion. An attempt lock stays with a supervised writer while the controller lock is free. Result admission checks the issued packet and destination, current process and occurrence, claimant, turn completion and artifact digests. This applies equally to EDN and Ladybug. Momotron makes a best-effort record of selected denials in `sessions/write-denials.jsonl`, retaining at most 64 entries. A missing line cannot prove permission. Worker authority covers the assigned outputs, reply and release evidence. The attempt guard excludes a second writer while work is live. Formatting follows artifact identity checks. Publication can retain that log as indexed evidence. Inspect the [role table and recovery steps](graph-runtime.md#write-authority-and-trust-boundaries) for actor attribution and limits. Administrative access, direct PIM use and same-UID writes are trusted. The graph runtime offers no shell isolation.

## ADR-009 · Keep trial authorization separate from execution

Historical live trials recorded authorization, prompt reservations and elapsed time. Those records remain part of the archived evidence. Graph execution treats a human request and its answer as durable state. A run result and authorization to publish are separate decisions.

## ADR-010 · Publish a portable graph review page

Requirements: REQ-MOMO-009, REQ-MOMO-010

The graph review page presents plan nodes, dependencies and runs. Node controls are keyboard-accessible and support comments. The page records the digest of the rendered revision. A loopback server authenticates comment saves with a launch token and checks Host, Origin and comments revision. An identical retry is acknowledged. Reusing the ID with a different payload conflicts.

Rendering and saving share the page lock at publication. The renderer reads the latest saved comments under that lock, marks missing targets as orphaned and atomically replaces the page. Feedback import creates independently named snapshots with the HTML digest, rendered revision and comments revision.

## ADR-011 · Use the PIM document API for durable graph execution

Requirements: REQ-MOMO-003, REQ-MOMO-005, REQ-MOMO-006, REQ-MOMO-007, REQ-MOMO-008

`graph binding` can succeed while a backend fails. Check `supported`, the selected `stores` flag and the imported `file` and `source_revision`. The graph runtime checks the binding's published contract compatibility and every required capability before opening a run. PIM owns readiness, process routing, attempts and outcome replay. Momotron owns agent packets, tool dispatch, policy resolution and local review artifacts. A tool resolves against the bundled registry and its pinned digests before the occurrence is claimed. Write tools check their postcondition before applying changes. A replayed tool attempt uses the same operation key.

## ADR-012 · Keep run stores in EDN files by default

Requirements: REQ-MOMO-019

A new run keeps its EDN store at `store/store.edn` under its reported `run_dir`, with an inline log and no owner process. New runs use `run/` and historical runs retain `runs/` under the state base. `start` and `rerun` take the backend from config `pim.store`, which is `edn` unless it names `ladybug`. Every other verb takes the backend from the store DSN in `run.json`, so a run keeps the backend it was created on and Ladybug runs keep working. Runs are not converted between backends.

An EDN store needs no owner process. Momotron reuses a PIM read session for queries within a verb, opening a fresh view after a write or an external wait. Ladybug keeps its owner and per-call reads. The graph capability gate checks the required Python binding features as well as the manifest before opening a run store. See [step cost by store backend](graph-runtime.md#step-cost-by-store-backend).

Momotron never compresses a run store. Compression keeps the resulting graph and discards the individual events, their actors and the command boundaries. A published run exports every command from genesis, and `result.edn` records whether the export does.

Momotron takes store identity, journal export, restore and lock timeouts from the PIM binding. It reports a lock timeout, a defective file and an unknown write outcome as `store-busy`, `store-defective` and `store-write-unknown`. It retries a lock timeout within the configured budget. PIM's structured contract codes determine whether settlement records a final refusal or fails the attempt so the task can retry.

**Local run records.** The [published run directory](graph-runtime.md#layout) stays local. Its export, index and pinned evidence support offline verification and restore. The live store, controller lease, `control.json`, `snapshot.json`, `handoffs.json`, private process inventory in `owned/`, `attempts/*/verification.json`, partial export and transient files are outside the portable index. `momotron init` manages Git exclusions for new run data, and existing tracked history stays in the index. Retain verified records separately before removing worktrees.

## ADR-013 · Format declared artifacts when a result is accepted

Requirements: REQ-MOMO-008

The controller takes the sha256 of each artifact a worker declares when it accepts the reply. Formatters configured under `format` in `.momotron/policy.json` run in that acceptance path, immediately before the digests, so the accepted digest is of the formatted bytes. The [graph runtime guide](graph-runtime.md#formatting-declared-artifacts) describes the key, the failure cases and the record in `attempt.json`.

Formatting is not a tool step of the `plan-task` process, for three reasons. A step after the worker's task would run after that task's result and digests were accepted. Tool arguments are single values and cannot carry the list of declared files. And a change to the process changes the pinned inputs of every run. The cost is that formatting is not a graph step: its evidence is in `attempt.json`, not in the journal.

Files under `.momotron/` are plan data and are never formatted. Initial publication reports drift from the latest accepted declarations. With a workspace, `--refuse-drift` rejects changed accepted bytes. [Verified publication](graph-runtime.md#drift-since-acceptance) also checks accepted evidence, HEAD and the remote ref, including on interrupted retries after the terminal record. An ordinary retry after that record uses indexed drift. Once publication completes, a repeat verifies the archive and returns stored drift and delivery evidence. Current delivery requires fresh checks.

## ADR-014 · Replace absolute bases in published graph runs

New runs tokenize process and guidance paths before pinning the inputs manifest digest. Policy
sources use the same token notation before entering the journal. The controller and worker
run in separate processes and use absolute paths for live handover. Maintaining both a
portable packet and a live packet would require changes to every packet writer and reader.
acpx could still echo the live paths in its output.

Publish replaces known bases in the same files it checks for credentials. It stages the
original digest and the information needed for a retry before rewriting a file. Verification
checks the published bytes and can trace an evidence reference to its original digest. Publish
reports remaining paths in indexed files and the graph export. The archive retains the bytes
of the pinned inputs and exported journal.

## ADR-015 · Scan credential patterns and share a separate EDN snapshot

Requirements: REQ-MOMO-005, REQ-MOMO-007, REQ-MOMO-014, REQ-MOMO-019

Momotron redacts token patterns from worker and tool outcomes after validation and before submission. This preserves the run's ability to continue and lets retries use the digest of the redacted response. Suspected assignments are reported because ordinary text can match. Publication checks the journal and indexed files that it cannot rewrite before writing the terminal node. The terminal node pins the index and the operator's publication decision across retries.

A published journal is the authority for commands, actors and provenance. Changing a recorded value would break the command digests. Compression discards those events, so Momotron compresses an identity-preserving import into a scratch EDN store and keeps the authoritative archive and run store intact. The sanitized snapshot records the original head, identity and digests for comparison and pins its own graph and index. PIM refuses redaction in protected positions and supports redacting compression on EDN only. See [credential handling](graph-runtime.md#credential-handling) and [sanitized copies](graph-runtime.md#sanitized-copies).

## ADR-016 · Bind optional knowledge evidence to its invoking revision

Requirements: REQ-MOMO-020

Run creation pins approved OKF consumer and generator bytes independently. It copies inert resources without evaluating a bundle or resolving Python packages. A research request with an explicit root uses the same registry, private snapshot and offline adapter as graph checks. The invocation freezes policy, UTC evaluation time and membership. Research reads require a live retrieval attempt and matching bytes. Publication retains verified citations and report digests on the initiating revision. Archive verification uses the recorded inputs and artifacts offline. Bundle conformance conveys no approval or integrity guarantee for the plan, its feedback, profiles or the archive. See [local OKF research](graph-runtime.md#local-okf-research).


## ADR-017 · Require independent evidence, approval and installation records for OKF updates

Requirements: REQ-MOMO-020

A local definition can outlive both its sources and the human review that verified it. A later edit can also arrive while the controller waits for permission. Treat each `okf-sync` invocation as a fresh comparison between selected evidence and one physical bundle. The parameterized process is opt-in. The CLI catalog includes the built-in process. Only the catalog entry with built-in provenance and its exact packaged path may satisfy the reserved ID. A project, user, or command-line process replacement cannot supply the writer. The wheel and standalone skill carry the same process, role, helper, dependency lock, registry, guides and example. Starting a normal plan requires neither a local bundle nor a warm validation cache.

### What each participant can authorize

The run pins the approved consumer and generator independently. A missing or changed external copy falls back to the packaged provider at pin time. Each run stores its selection in `inputs/manifest.json` alongside provider hashes. The installation test checks cold refusal before `okf setup`, then compares live verification and receipt evidence in both offline deployments. Later provider removal cannot redirect an existing run. Execution verifies the recorded bytes. The issue selects the bundle, selection file, selection digest and validation strictness. The dispatcher derives the destination binding, scope, proposal and staged manifest digests from PIM-accepted outputs. This prevents a caller from choosing a different stage or manufacturing an input by setting an extra parameter.

Only the foreground comparison sees the permitted view. Feedback verification uses the original HTML and EDN with the matching JSON and Markdown privately. The worker gets the accepted statement and evidence references. It can submit structured claims and a rationale. The controller checks them against the pinned comparison. The private tree combines deterministic edits with the base, validates and scans the complete tree, checks links and records the exact diff and verification changes. Formatting rules selecting a protected path block work before mutation. The operator can stop before a large tree is staged, then accept or reject the exact report. A request binds the store, mount, owner generation, occurrence, destination identities, inputs, policy, helper and report. The first human reply is sealed against that subject. A fresh invocation cannot inherit it.

### What survives a failure

The writer takes a controller lease guard and an exclusive advisory lock on the verified directory descriptor. It repeats identity and policy checks under that lock. It durably records the original files, modes and absent paths in private storage before placing an exclusive, operation-bound intent in the bundle. It installs reviewed bytes one file at a time and updates the log last. Competing stores see the intent even during discovery. Advisory locking depends on cooperating writers and filesystem support. It provides no atomic multi-file view to readers. A replacement directory containing identical bytes remains a different destination.

After installation the writer reopens the live tree and repeats validation, scan, membership and binding checks. The receipt identifies the operation, decision, evidence and actual file hashes. The result includes these artifacts before PIM computes its digest. No-change uses a separate deterministic receipt and leaves the bundle untouched. On restart the controller checks the running attempt against its original evidence under the destination lock through PIM acceptance. If PIM already accepted the same payload, acknowledgement replay reads that accepted result without consulting or changing the destination. Publish-time drift detection still compares the declared file hashes.

An unfinished intent fences the destination. The same attempt can continue over the recorded old or installed states. A third state needs review of the observed hashes and inverse operations. A human reconciliation answer authorizes only that restore list. The writer first preserves affected current bytes, durably revokes the operation, restores matching proven installs and retains external edits. It verifies the result before removing the intent and settling the old attempt as failed. All revised work needs a fresh accepted proposal and review. The [operator steps](graph-runtime.md#review-and-apply-a-selected-okf-revision) describe backups, refusal, recovery and offline verification.

## ADR-018 · Observe work and deliver handoffs within one run

Requirements: REQ-MOMO-021, REQ-MOMO-024

Only the latest eligible run can be watched. A superseded, stopped, sealed or legacy run without control state cannot acquire a watch. `graph watch` samples state with bounded probes and runs the pinned `plan-observer` process in disposable storage. The observer epoch identifies the current timer. The controller token identifies the permitted writer. The control generation revokes work across a stop. A request generation protects one operator decision. After lease expiry the operator can start a replacement timer that claims a new epoch while preserving the control generation and cursor. It records gaps and reconciles fresh facts before delivering another wake. Watching gives no right to replace a missing controller. The operator must inspect the run and authorize a launch.

`graph observe` uses saved samples for watched runs or explicit snapshots and a bounded live probe otherwise. A stale or incomplete read can leave the current state unknown. On a gap or probe timeout, preserve the historical sample and inspect the live run before acting. Check identity, freshness and age before relying on a decision. Historical samples describe earlier work. Heartbeat proves liveness only. Changes to accepted results, artifacts, the frontier or verification checkpoints show progress. Probe cleanup releases temporary store ownership without shutting down other clients.

`handoffs.json` records durable events by generation and attempt. Delivery checks the current observer epoch, control generation and run state. The journal keeps pending, claimed and acknowledged entries. An accepted PIM result can settle a redundant wake. Only an already authorized controller claims wakes at a decision boundary after reobserving. Duplicate notifications confer no extra effects. Foreground work stays with the foreground session. See [watch a single run](graph-runtime.md#watch-a-single-run).

## ADR-019 · Revoke execution before process cleanup

Requirements: REQ-MOMO-022

An authorized hard stop increments the run control generation and revokes queued writes, turns and launches before cleanup. Repeat stop to refresh inventory in the same stopped generation. Compare `shutdown.complete` and the `gone`, `live` and `unknown` receipt sets with actual effects. Wait for live processes, resolve uncertain identities and inspect unregistered descendants and external writes with the operator. Process identity checks limit signaling to verified owned processes.

After reconciliation the operator can authorize `graph control-resume` with the exact stopped generation and original canonical workspace. See [hard stop and explicit restart](graph-runtime.md#hard-stop-and-explicit-restart). The runtime rejects stale generations, unsettled submissions, superseded or terminal runs and incomplete shutdown. A successful lift advances the generation. Gates, holds and deadlines still apply. Launch the same eligible run separately.

## ADR-020 · Seal observation at terminal publication

Requirements: REQ-MOMO-023

Publication checks store identity. A watched run, existing observation, journal or verified delivery triggers a portable observation. It records the outcome, generation, progress, gaps, handoff dispositions and shutdown inventory along with applicable acceptance checks. Under the controller guard, terminal commit rejects intervening control changes, revokes the observer lease and seals controlled runs against further monitoring writes. The portable index retains `controller/observer.json` when present, accepted attempt records, the applicable delivery receipt and indexed session evidence. Private coordination files stay local. Offline verification detects changes to indexed evidence without contacting the remote.
