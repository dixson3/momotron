---
title: How Momotron works
brand: Momotron
version: "Python runtime · d055d88"
footer: "Momotron · James Dixson · Implementation guide"
source: embed
numbered: true
contentsLabel: How Momotron works
intent: explanatory
audience: Technical team leads and developers who use coding agents and need to understand planning, execution and authority.
status: ready
---
# How Momotron works

Momotron records what a team plans to do, what workers tried and which results the graph accepted. A plan is a text file in Extensible Data Notation (EDN). The project’s `plans_root` defaults to `.momotron/plans`. Default plans keep runs beside the definition under `run/`. A custom collection keeps local runs under `.momotron/state/<key>/run/`, keyed by the source directory. Use the returned `run_dir`. Each run owns a PIM store, normally one EDN file.[^layout]

Suppose a team wants to prepare a release. Its plan might include building the package, checking the release notes, and asking a person whether to publish. Momotron can schedule the first two independently and keep publication waiting on the decision. The same dependency applies when a different session resumes the run.

## A run pins its inputs {nav="Run inputs"}

The plan defines tasks, dependencies, and the processes that tasks invoke. Validation saves a revision identified by a digest of the plan’s meaning. Starting a run records the revision, processes, role instructions, and tool versions it uses. The run mounts those definitions into PIM, making them available under named identities. A later validated revision receives a distinct mount identity when it is used for execution.[^layout]

An operator can use `resume` to reopen and check the original store. Continuing work requires a separate execution command. `graph rerun` starts another run with a fresh store.

## Planning and review follow the revision {nav="Planning"}

The calling session takes the first review packet from `plan start` and submits that attempt before requesting the next packet. A reviewer and a red-team reviewer work on the same revision independently. When review requests a revision, the caller edits the plan and supplies a disposition for each finding. Both reviewers check the revised digest. Execution begins only after validation. PIM can retain earlier review rounds with the revisions they examined.[^planning]

## Execution records attempts before dispatch {nav="Execution"}

A new run normally uses a native Python controller. In agent mode a separate agent directs the same guarded operations. Momorun pins agent mode and its chosen model for the controller and worker. PIM claims a ready step and assigns an attempt before the runtime sends its packet to the acpx worker. The worker writes a structured result and signals that all writers have finished. An independent waiter records completion. The runtime checks the launch, deadline, release, packet contract and declared artifacts before accepting the reply.[^execution]

Momotron saves a pending outcome and digest, submits them to PIM and records the acknowledgement. If the acknowledgement goes missing, executing the same eligible run can settle the identical digest. `resume` only checks the store. PIM refuses a conflicting outcome. Wait for a surviving writer. Missing completion or release evidence can put the attempt on hold. Preserve receipts and inspect the destination with the operator. A worker may already have changed another system.[^execution]

```mermaid src="diagrams/attempt-sequence.mmd" alt="The native or agent controller requests a PIM claim through Momotron. The acpx worker writes and releases the reply. Momotron checks timely completion, release and artifacts, saves a pending digest, submits it to PIM and records the acknowledgement." caption="A supervised attempt. The runtime checks completion and writer release before saving the outcome. Execution can replay the same pending digest if acknowledgement is interrupted."
```

## Operator decisions stay with the run {nav="Decisions"}

When execution exits 11, inspect the selected run for open requests, including those in the controller agent’s observation. An answer binds the current request ID, generation, listed choice and actor. A rejected gate blocks dependent work while independent branches can continue. A hold or rejection can leave no request to answer. Inspect the evidence before continuing.[^execution]

The controller’s lease token protects writes when ownership changes. The runtime checks authority again before committing. It keeps up to 64 selected write denials when logging succeeds. A separate timer can watch the latest eligible run and save a snapshot. `graph observe` reads that sample or uses a bounded live probe on an unwatched run. Check freshness before using it. A gap or an unknown reading calls for inspection. A replacement timer takes a new observer epoch and checks for missed work. Only an authorized controller can claim the saved handoff. The operator still has to arrange a new launch if the controller dies.[^watch]

A hard stop advances the run generation before shutdown and invalidates queued work. Reconcile live processes, uncertain receipts and effects. After confirmed shutdown and operator approval, `graph control-resume` checks the stopped generation and original canonical workspace. It lifts the fence. Launch separately. Terminal publication seals the run. The archive carries indexed attempt evidence and a summary when watched. Private process receipts and live control files stay local. Verified delivery checks accepted files, HEAD and the remote ref on the first publish and on interrupted retries. An ordinary retry after the terminal record reuses the saved drift report. A completed archive preserves those readings. To establish current delivery, check the workspace and remote again.[^watch]

## A review page records comments and their source {nav="Review page"}

`render` writes a standalone HTML page with nodes, dependencies, and discovered runs across revisions of that plan. Readers can select nodes with the keyboard. `serve` runs a loopback server so reviewers can save comments into the page. Render and save share a lock at publication, so comments saved during a render carry forward. `feedback import` creates a separate snapshot with the rendered revision, the HTML digest and the comments revision.[^review]

## Installation and verification {nav="Using it"}

Run `momotron graph binding`. Even when the command succeeds, require `supported: true` and a true entry for your backend under `stores`. Check `file` and `source_revision` because `site` can name a fallback checkout. Inspect `problems` and `store_problems` for failures. Use `b1ad0f6` as a baseline and verify `pim-plan-contract` v3, capability versions and features. `momotron selftest` uses a scripted worker. Real work needs acpx 0.27.4, a configured adapter and credentials for the selected model.[^verification]

The quick-start guide covers skill installation, planning, execution, and review. The runtime guide lists the commands and the files they produce. [Quick start](../README.md) · [Graph runtime guide](graph-runtime.md)

## Notes {-}

[^layout]: [Run layout and pinned inputs](graph-runtime.md#layout) · [Run store backends](graph-runtime.md#run-store-backends) · [Implementation](../skills/momotron/scripts/momotron_lib/graph_layout.py)
[^planning]: [Foreground planning and validation](graph-runtime.md#planning-and-validation-foreground) · [Planning tests](../tests/test_graph_planning.py)
[^execution]: [Execution, leases and interventions](graph-runtime.md#execution-controller-worker-and-observer) · [Execution tests](../tests/test_graph_execute.py) · [Lease tests](../tests/test_graph_lease.py) · [Write authority](../tests/test_write_authority.py) · [Completion and release](../tests/test_surviving_dispatch.py)
[^watch]: [Watching a run](graph-runtime.md#watch-a-single-run) · [Stop and restart](graph-runtime.md#hard-stop-and-explicit-restart) · [Handoff tests](../tests/test_observer_delivery.py) · [Publication evidence](../tests/test_observer_publish.py)
[^review]: [Graph renderer](../skills/momotron/scripts/momotron_lib/engine.py) · [Feedback tests](../tests/test_graph_feedback.py)
[^verification]: [PIM binding setup](pim-backend.md) · [Compatibility tests](../tests/test_graph_layout.py) · [Lifecycle tests](../tests/test_graph_e2e.py)
