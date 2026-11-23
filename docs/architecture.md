---
type: Architecture
okf_spec: MOMOTRON-DOC
description: Architecture decisions for graph planning, execution and review in Momotron.
---
# Momotron architecture decisions

Momotron runs EDN graph plans in per-run PIM stores. The [graph runtime guide](graph-runtime.md) describes the CLI and on-disk layout. The [implementation audit](validation/adr-implementation-audit.md) records the earlier design at its audited revision.

## ADR-001 · Trace behavior to executable evidence

Requirements: REQ-MOMO-001, REQ-MOMO-012, REQ-MOMO-013

Tests associate requirements with `req(...)` markers. The requirements matrix maps IDs to test modules. Installation tests exercise the skill and wheel. The graph lifecycle tests exercise planning and execution against a native PIM binding. A handoff records the revision, environment, commands, results and skipped checks. A fake worker can verify the dispatch contract and recovery without certifying a live provider.

## ADR-002 · Package the CLI and skill resources together

Requirements: REQ-MOMO-002, REQ-MOMO-011

The skill copy and wheel ship the same runtime, EDN process definitions, roles, tool registry and review assets. Resource discovery begins at the installed module. Skill registration, CLI installation, project initialization and provisioning the native PIM binding are separate operations.

## ADR-003 · Pin the inputs of each run

Requirements: REQ-MOMO-003, REQ-MOMO-004

Plans live under `.momotron/plans/<plan>/`. Validation snapshots the EDN definition by semantic digest. A run pins its revision, invoked and bundled processes, selected guidance and tool digests in an inputs manifest. PIM mounts each pinned definition in the run store. Revised validated definitions receive distinct mount names. Resume opens the recorded store. An explicit rerun creates another store.

## ADR-004 · Let graph dependencies determine readiness

Requirements: REQ-MOMO-005

PIM validates the plan and computes dependencies, containment and process occurrence readiness. Momotron schedules ready work and applies its decision gates before dispatch or close. A plan-level decision task remains open after rejection, so its direct and transitive dependents stay blocked across resume. Independent branches can proceed.

## ADR-005 · Persist attempts and results before acknowledging them

Requirements: REQ-MOMO-006, REQ-MOMO-007

PIM records occurrence claims and assigns attempt identities before Momotron dispatches work. A worker returns a result for that attempt. Momotron validates it against the issued contract, writes a pending acceptance record with the outcome digest, submits it to PIM and records the acknowledgement. On resume, settlement can send the same acceptance again. PIM acknowledges an identical replay and refuses a conflicting result.

## ADR-006 · Bind review to an identifiable plan revision

Requirements: REQ-MOMO-004, REQ-MOMO-007, REQ-MOMO-014

Planning hands out attempt-specific review packets. Reviewer and red-team roles work independently. A revision request requires dispositions for its findings. Policy resolution and sealing are tied to the validated revision and execution mount. Human interventions carry their request identity and generation. `--actor` records the operator name supplied by the caller. Authentication belongs to the invoking environment.

Review guidance distinguishes `BLOCKING`, `NONBLOCKING` and `DEFERRED` findings. A blocking finding identifies the consequence, evidence and minimum fix.

## ADR-007 · Keep controller and worker sessions subordinate to a run

Requirements: REQ-MOMO-008, REQ-MOMO-017

A run records separate acpx controller and worker sessions. The controller requests bounded decisions and prompts the worker through Momotron. Workers receive an attempt packet and submit a result. Session restart resumes against stored claims and accepted results. The foreground observer reads state and relays operator decisions.

## ADR-008 · Fence the controller and expose observation separately

Requirements: REQ-MOMO-015, REQ-MOMO-016, REQ-MOMO-018

The controller lease identifies the current owner and its fencing token. Controller state records the heartbeat, current work and session identities. Observation reads state without acquiring a controller lease or dispatching work. The operator can inspect interventions before answering them.

## ADR-009 · Keep trial authorization separate from execution

Historical live trials recorded authorization, prompt reservations and elapsed time. Those records remain part of the archived evidence. Graph execution treats a human request and its answer as durable state. A run result and authorization to publish are separate decisions.

## ADR-010 · Publish a portable graph review page

Requirements: REQ-MOMO-009, REQ-MOMO-010

The graph review page presents plan nodes, dependencies and runs. Node controls are keyboard-accessible and support comments. The page records the digest of the rendered revision. A loopback server authenticates comment saves with a launch token and checks Host, Origin and comments revision. An identical retry is acknowledged. Reusing the ID with a different payload conflicts.

Rendering and saving share the page lock at publication. The renderer reads the latest saved comments under that lock, marks missing targets as orphaned and atomically replaces the page. Feedback import creates independently named snapshots with the HTML digest, rendered revision and comments revision.

## ADR-011 · Use the PIM document API for durable graph execution

Requirements: REQ-MOMO-003, REQ-MOMO-005, REQ-MOMO-006, REQ-MOMO-007, REQ-MOMO-008

The graph runtime checks the binding's published contract compatibility and every required capability before opening a run. PIM owns readiness, process routing, attempts and outcome replay. Momotron owns agent packets, tool dispatch, policy resolution and local review artifacts. A tool resolves against the bundled registry and its pinned digests before the occurrence is claimed. Write tools check their postcondition before applying changes. A replayed tool attempt uses the same operation key.
