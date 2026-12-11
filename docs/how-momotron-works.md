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

Momotron records what a team plans to do, what its workers have attempted, and which results the system has accepted. A plan lives in a text file written in Extensible Data Notation (EDN) under `.momotron/plans/`. Each run has its own PIM store, which records the state needed to resume work after a session ends. By default the store is a single EDN file in the run directory.[^layout]

Suppose a team wants to prepare a release. Its plan might include building the package, checking the release notes, and asking a person whether to publish. Momotron can schedule the first two independently and keep publication waiting on the decision. The same dependency applies when a different session resumes the run.

## A run pins its inputs {nav="Run inputs"}

The plan defines tasks, dependencies, and the processes that tasks invoke. Validation saves a revision identified by a digest of the plan’s meaning. Starting a run records the revision, processes, role instructions, and tool versions it uses. The run mounts those definitions into PIM, making them available under named identities. A later validated revision receives a distinct mount identity when it is used for execution.[^layout]

`resume` reopens the existing store. `graph rerun` starts a new run with a fresh store. This lets an operator distinguish recovery of an interrupted attempt from another execution of the plan.

## Planning and review follow the revision {nav="Planning"}

The calling session starts planning and takes one packet at a time. A reviewer and a red-team reviewer work on the same revision independently. When review requests a revision, the caller edits the plan and supplies a disposition for each finding. A subsequent review checks the new digest. PIM can retain earlier review rounds with the revisions they examined.[^planning]

## Execution records attempts before dispatch {nav="Execution"}

PIM reports which work is ready. The controller asks Momotron to claim an occurrence, an instance of a process step. The claim establishes an attempt identity before the controller hands the worker a packet. The worker submits a structured result, and Momotron validates it against the attempt’s contract.[^execution]

Before reporting an outcome to PIM, Momotron writes a pending record with its digest. It records the acknowledgement after PIM accepts the outcome. If the controller stops between those writes, its replacement can resend the pending outcome. PIM acknowledges an identical replay and refuses a conflicting result.[^execution]

```mermaid src="diagrams/attempt-sequence.mmd" alt="PIM records a claim, then the worker receives the packet. Momotron saves the outcome before submitting it to PIM and records the acknowledgement afterward." caption="The normal path for an agent attempt. A restart between submission and acknowledgement replays the saved outcome."
```

## Operator decisions stay with the run {nav="Decisions"}

A plan-level decision task records a request for the operator. The answer names the request and its current generation. Approval lets the decision task close. Rejection keeps downstream work blocked across resume, while an independent branch can continue. The actor field records the supplied operator name. The environment that invokes the CLI handles authentication.[^execution]

The controller holds a time-limited lease. Its token changes when ownership passes to another controller, and an expired token cannot renew the lease. The observer can read the heartbeat, current work and open requests without acquiring the lease. Long worker dispatches renew the lease and check its ownership before accepting a reply.[^execution]

## A review page records comments and their source {nav="Review page"}

`render` writes a standalone HTML page with nodes, dependencies, and runs. Readers can select nodes with the keyboard. `serve` runs a loopback server so reviewers can save comments into the page. Render and save share a lock at publication, so comments saved during a render carry forward. `feedback import` creates a separate snapshot with the rendered revision, the HTML digest and the comments revision.[^review]

## Installation and verification {nav="Using it"}

The skill and standalone CLI ship the same graph processes and review assets. Execution requires a native PIM binding that advertises a compatible plan contract and the required capability versions. The compatibility check accepts v2 and v3. The native graph suite ran against v2, and a manifest fixture exercises v3 acceptance.[^verification]

The quick-start guide covers skill installation, planning, execution, and review. The runtime guide lists the commands and the files they produce. [Quick start](../README.md) · [Graph runtime guide](graph-runtime.md)

## Notes {-}

[^layout]: [Run layout and pinned inputs](graph-runtime.md#layout) · [Run store backends](graph-runtime.md#run-store-backends) · [Implementation](../skills/momotron/scripts/momotron_lib/graph_layout.py)
[^planning]: [Foreground planning and validation](graph-runtime.md#planning-and-validation-foreground) · [Planning tests](../tests/test_graph_planning.py)
[^execution]: [Execution, leases and interventions](graph-runtime.md#execution-controller-worker-and-observer) · [Execution tests](../tests/test_graph_execute.py) · [Lease tests](../tests/test_graph_lease.py)
[^review]: [Graph renderer](../skills/momotron/scripts/momotron_lib/engine.py) · [Feedback tests](../tests/test_graph_feedback.py)
[^verification]: [PIM binding setup](pim-backend.md) · [Compatibility tests](../tests/test_graph_layout.py) · [Lifecycle tests](../tests/test_graph_e2e.py)
