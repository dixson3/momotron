# RFC 1 · Prove an independent Momotron controller in Python

**Proposed for review** · Baseline [5794b65](https://github.com/dixson3/momotron/tree/5794b65bb5892e77c85565fadc7448a9530690f0) · [#14](https://github.com/dixson3/momotron/issues/14) · [#15](https://github.com/dixson3/momotron/issues/15) · [#49](https://github.com/dixson3/momotron/issues/49)

## Direction and scope

Give each active run a **deterministic controller** that can outlive the initiating chat. Let operators register selected runs with an **optional local supervisor** that can recover a dead controller. Ship the controller first. It should finish a healthy run with the chat closed and the supervisor absent.

This separates two promises. A detached controller provides continuity while it is alive. Registration adds bounded recovery when it dies. PIM remains authoritative for attempts, accepted results and guarded closure in both modes. Agents still plan, review and perform work. A future consultation can be a recorded assignment with a question and a deadline. The model need never keep a shell loop alive.

### Implementation choice

Complete the per-run controller **and the optional supervisor in Python**. Ship the direct path first, then exercise the service and recovery paths through Momorun. Both belong to the reference implementation. Keep the public receipts, scripted failures and observed results as the inputs to the [Rust port](./rust-orchestrator-assessment.md). Work on that port starts after [#49](https://github.com/dixson3/momotron/issues/49) passes the proof below.

## Three problems, three tests

| Issue | Evidence and failure | What would prove the fix |
| --- | --- | --- |
| [#14](https://github.com/dixson3/momotron/issues/14) | `execute --timeout 5400` generates a dispatch command without that option. Dispatch defaults to 1,800 seconds. The original reporter observed the omission without a timeout. | A fake clock advances past 1,800 seconds. The worker still has the requested 5,400-second budget. The launch receipt, dispatch and worker agree. |
| [#15](https://github.com/dixson3/momotron/issues/15) and [#12](https://github.com/dixson3/momotron/issues/12) | An agent backgrounded dispatch and ended its turn. The worker continued without a controller to accept its result. The reporter finished ten owners using the existing verbs in a foreground loop. | Close the initiating client mid-dispatch. The same controller accepts the result, performs guarded close and advances to the next owner without another prompt. |
| [#49](https://github.com/dixson3/momotron/issues/49) | Detachment alone cannot replace a crashed controller. Restarting blindly can start a second writer or undo a deliberate stop. | Kill the controller after the worker writes its result. A supervisor recovers the same run, accepts that attempt once and closes it. A second run continues throughout. A stopped run stays stopped. |

Our [#67 archive](../.momotron/plans/okf-sync/runs/20261226-01/controller/) contains five controller launches. All five dispatch templates omit `--timeout`. Their receipts lack an effective timeout and a final exit status. The [Momorun launcher](../skills/momorun/scripts/execute) requested 3,600 seconds. Two attempt results report no worker result and acpx exit 3. These records establish the propagation and reporting gaps. They do not establish why each controller exited. Preserve separate timestamps and reasons for client disconnect, controller exit, worker exit and timeout in the new design.

## Process and authority boundaries

```mermaid
flowchart TD
    CLI[CLI or Momorun] -->|start directly| C[Per-run deterministic controller]
    CLI -->|register or change desired state| S[Optional local supervisor]
    S -->|inspect and replace under a fence| C
    S -->|inspect and replace independently| D[Another run controller]
    C -->|step, dispatch, settle, close| R[Momotron execution verbs]
    R -->|claims, decisions and results| P[(Run PIM store)]
    R -->|one attempt| W[Worker adapter or deterministic tool]
    W -->|result and evidence| R
    H[Human operator] -->|answer a specific request| R
    CLI -->|read status| O[Bounded observer]
    O -->|read state and checkpoints| R
```

| Component | Owns | Limits |
| --- | --- | --- |
| CLI and Momorun | Launch, optional registration, waiting, inspection and explicit operator commands | Closing a client detaches its wait. An ordinary status request never starts work. |
| Local supervisor | Registration, scheduled probes, restart eligibility, backoff, escalation and shutdown inventory | No graph decisions, task retries, worker prompts, approvals, publication or Git operations. One unavailable project cannot block another. |
| Per-run controller | One lease, deterministic advancement, dispatch, evidence settlement and guarded close through the existing runtime | One active writer per run. Yield on human or foreground work. Respect every execution policy and rework limit. |
| Worker adapter | Start and track one assigned turn, capture exit and produce attempt-scoped output | A file is evidence until the controller validates it and PIM accepts it. |
| PIM | Run facts, legal transitions, process holders, replay and closure | A service registry cannot change a graph outcome. |

This implements the [local recovery milestone](orchestration-roadmap.md#delivery-order). Keep the run boundary and fencing in [architecture decisions ADR-007 and ADR-008](architecture.md). On adoption, amend ADR-007 to allow a native controller without a controller model session. Keep EDN and Ladybug local stores, one worker at a time per run and the existing publication format. Shared servers, role pools and cross-host failover are separate work.

### Why this split

| Design | Survives an agent turn ending | Recovers a dead controller | Operational cost |
| --- | --- | --- | --- |
| Longer timeouts and stronger prompt instructions | Depends on the host shell | Manual | Small change, retains the incident mechanism |
| Native per-run controller | Yes, within the host process lifetime | Manual | One local process per active run |
| Native controller with optional supervision | Yes | Bounded, for registered runs | One additional service per user and a durable registration index |

A single mandatory daemon would also have to be available for every one-off CLI run. Keeping a process per run isolates store lifetimes, credentials and failures. The supervisor can restart independently of a healthy controller. Use a host service manager to keep the supervisor alive where unattended recovery is required. Initial operation can use a foreground service in a persistent host session. A host reboot requires a running service to resume reconciliation.

## Execution contract

The existing [controller role](../skills/momotron/graph/processes/plan-controller/agents/controller.md) already specifies a mechanical loop. [The CLI](../skills/momotron/scripts/momotron_lib/verbs_graph.py) currently launches a controller prompt and uses its PID for a sequence of verbs. [The runtime](../skills/momotron/scripts/momotron_lib/graph_execute.py) already implements the decisions, a lease, per-attempt exclusion, keepalive, settlement and replay.

Extract one shared driver around `Controller.controller_step`, `dispatch` and `close_owner`. Keep the stepped commands callable. Run the same handlers in the native process with an explicit owner, PID and token. Select deferred dispatch during step and supply the worker adapter only during dispatch. Preserve step bounds, decision packets and the foreground `okf-context` path. The existing `run_loop` also executes work inline and ensures agent sessions. Consolidate it behind the same tested transitions before using it as a public driver.

1. Resolve the exact run and verify its binding, pinned inputs, execution policy and authority. Persist a launch intent before spawning. A detached child claims a unique owner under the run lock, records its process identity and signals readiness. Return a launch receipt only after this handshake or an explicit bounded startup failure. A lost client response can be resolved by inspecting the launch ID.
2. Reconcile outstanding attempts before requesting more work. Reopen short-lived store views at each boundary. Release read views and store locks before waiting on a worker, timer or client. A controller heartbeat must continue during a long dispatch.
3. For `work-ready`, execute exactly the requested dispatch or guarded close and step again. Apply a bounded step budget per pass. If the budget expires with measured progress, yield and reschedule. With no eligible action or progress, persist a reason and next wake condition. Avoid a tight polling loop.
4. For `blocked-human` or foreground input, persist the exact request generation or attempt, release the execution lease and park. Never turn an OKF comparison into an unrestricted acpx assignment. A valid answer or foreground reply makes the same run eligible for one continuation. With no supervisor, an operator resumes explicitly.
5. On terminal state, record the outcome and release ownership. On an uncertain store write, reconcile by the original identity before taking another action. Escalate conflicting evidence, incompatible bindings, invalid inputs and exhausted budgets. Preserve the operator decision paths for rebuild, rerun and amendments.

### Independent clocks

| Clock | Proposed behavior |
| --- | --- |
| Worker prompt | Keep `--timeout` in seconds, default 1,800. Validate a positive value. Pin it in the execution launch record, controller packet, dispatch and attempt evidence. Recovery preserves the active attempt's original deadline. A later launch can change the value for future attempts with an auditable override. |
| Controller | Native execution has no model-turn deadline. During migration give the legacy controller prompt its own recorded budget. Preserve the existing legacy default and expose a separate override. Record actual termination and cleanup grace separately. |
| Caller wait | `--wait` watches the run until a terminal state or actionable wait. A proposed `--wait-timeout` bounds only this caller. Return the existing in-progress outcome with a receipt on expiry. Reopen the store for the final observation to cover [#13](https://github.com/dixson3/momotron/issues/13). |
| Lease and observation | Keep the existing 60-second lease initially. Renew at most 20 seconds apart. Start with 30-second service probes, a five-second observation deadline and diagnosis after five minutes without substantive progress. These are tunable starting values. |

Use monotonic deadlines for elapsed time and UTC for audit. Persist host boot identity and enough start/deadline information to reconstruct the remaining budget. If the original process or elapsed time cannot be established after restart, report uncertainty before allowing another writer.

## Supervision and safe recovery

### Durable identity and authority

Start with a single host, a single OS user and trusted projects. Use a private per-user SQLite registry for discovery and probe scheduling, with a unique entry for each run binding. Store project, canonical workspace and directory identity, plan, explicit run ID, backend, [store identity](../skills/momotron/scripts/momotron_lib/graph_layout.py), runtime version and approved launch configuration. Check the pinned manifest at startup and on resume. Apply [#47](https://github.com/dixson3/momotron/issues/47) worktree and branch checks only when requested. A missing checkout or changed identity blocks execution. If the selected run has been superseded, report both IDs and require explicit selection. Never follow `latest` during recovery.

Use a private, atomic run-local control record under the existing controller lock as the authority for desired state, registration ID, generation, launch reservation, restart history and consumed wake events. The registry points to it. Register by inserting a pending index entry, writing the binding under the run lock and then activating the entry. Reconcile interrupted registration by matching IDs. Inconsistent or missing records fail closed. Unregister by fencing the entry before removing the index pointer. Losing the index disables automatic recovery. It cannot turn a stopped run back on.

Keep three identities distinct.

- **Control generation** invalidates queued work after a stop, resume or change of authority. Capture it when scheduling and check it again under the run lock immediately before launch and claim.
- **Controller lease token** increases with ownership. Require the token and a verified owner identity on every mutation path, including preparation, tool invocation, settlement, hooks and close. A public PID cannot confer authority. In native mode, keep ownership inside the child and reject competing CLI mutations. Route allowed external replies through an attempt-scoped inbox. Preserve explicit operator answer and stop commands. When a foreground reply arrives for a parked run, allow one fenced continuation to validate it before advancing. A malformed reply leaves the wait in place.
- **PIM attempt and claimant** identify the work. Replacing a controller does not create a new attempt or transfer a process holder. Use [#35](https://github.com/dixson3/momotron/issues/35) for a real holder transfer. Until available, park cases requiring that transfer.

The current [CLI](../skills/momotron/scripts/momotron_lib/verbs_graph.py) derives lease identity from the active prompt and accepts `worker-reply` directly. Audit those paths and enforce [#7](https://github.com/dixson3/momotron/issues/7) before enabling unattended takeover. Recheck ownership at the point of each guarded write. Use short critical sections and a consistent lock order. A lease cannot undo arbitrary shell writes. Same-user processes with unrestricted shell access remain a trust boundary. Use only approved executables and project-specific credential references. Never copy a service environment or bearer secret into a packet, receipt or archive.

### Recovery order for an interrupted dispatch

Record a dispatch intent **before** starting the worker. Track attempt, adapter session and turn, host boot ID, process start identity, ownership of children and deadline. Serialize launch with the attempt lock and stop fence. Make the worker adapter report its own start and completion independently of the controller when possible. A successful spawn followed by a crash before recording the PID is ambiguous. Query the adapter by the original identity or escalate.

On startup, timer expiry or a relevant event, perform bounded probes independently for each eligible registration. Recheck desired state under lock before acting. After acquiring the run lease, reconcile in this order.

| Evidence | Required action |
| --- | --- |
| PIM accepted the attempt or an acknowledgement exists | Check the attempt and digest against PIM. Repair missing acknowledgement through the existing replay path. A conflict blocks the run. |
| `pending.json` exists | Replay the recorded submission for the same claimant. Preserve `refusal.json`, OKF receipt and workspace checks. Distinguish a never-accepted submission from a lost acknowledgement. |
| Final `result.json` exists without pending submission | Confirm the producer has finished or atomically handed off. Validate the current packet, attempt, output and artifacts through the normal acceptance path. A late reply cannot overwrite a newer attempt. |
| Worker is still active | Observe it through its adapter. Wait for the result under the original deadline. Controller loss alone never authorizes duplicate work. |
| A worker may have run, but no valid result exists | Reconcile deterministic tool postconditions by operation key. For unknown shell effects, preserve the checkout and request inspection. Never infer that an absent reply means no edits. |
| No dispatch started and the claim is still eligible | Let the run controller perform one authorized dispatch. A confirmed terminal failure follows the existing PIM retry or intervention policy. |

Guarantee at most one accepted outcome per attempt. External programs may have already changed files before dying. Automatic recovery requires positive evidence that another writer cannot overlap and that replay is safe.

### Operator control

The following syntax is illustrative. Existing `resume` continues to reopen and verify a run. The proposed `service resume` changes supervision state explicitly.

```bash
# Native execution without a service
momotron graph execute example --run RUN --workspace ./checkout --controller native --timeout 5400
momotron graph observe example --run RUN --compact

# For unattended recovery, run this under the host service manager
momotron service serve

# In another terminal, register an eligible run
momotron service register example --run RUN --workspace ./checkout --timeout 5400
momotron service inspect REGISTRATION
momotron service suspend REGISTRATION
momotron service resume REGISTRATION
momotron service drain REGISTRATION
momotron service stop REGISTRATION --hard
momotron service unregister REGISTRATION
```

| Operation | Durable effect |
| --- | --- |
| Register | Bind an explicitly selected run. Verify a matching live native controller or authorize a single launch. Registration of a terminal run cannot restart it. |
| Inspect | Return the last snapshot immediately with age, owner, phase, attempt, last progress, pending decision, deadline, next probe, restart budget and reason. Show stale or unavailable observations explicitly. |
| Suspend | Suppress new claims, wakes and restarts. Park at the next safe boundary. An already running worker may finish and leave evidence. Defer any new acceptance until resume. |
| Resume | Revalidate identity and advance the control generation. Outstanding human decisions and unresolved effects remain binding. |
| Drain | Allow the current assignment to finish **and settle**, then suspend before claiming another. Report unfinished settlement if the controller dies during drain. |
| Stop | Persist a stop fence first. Cancel owned work, join monitors and report survivors. Hard stop can escalate after a grace period only for verified owned children. A surviving process blocks redispatch. |
| Unregister | Require an inactive or terminal run with no unresolved child ownership. Remove supervision and preserve the run and evidence. |

Supervisor shutdown leaves healthy detached controllers operating and reports them separately from leaked children. Explicit run stop persists across supervisor restarts. Two supervisors may race to inspect a run. Only one launch reservation can succeed for the same generation. A replacement must verify the prior process is gone or fenced, including any potentially live writer. An expired heartbeat alone proves neither.

Start with a proposed limit of three automatic **controller replacements** in 30 minutes per run, with delays of 5, 30 and 120 seconds and jitter. Persist the count across service restarts. Exhaustion records the reason and requires operator action. Never replace a controller for a blocked, suspended, stopped, draining or terminal run. A human or foreground wait ends only when the matching input is accepted. Deduplicate a valid wake by registration, generation, request or attempt and accepted event ID. An inbox notification can request validation only. Persist launch intent and reconcile delivery before marking the wake consumed. Controller recovery grants no provider retries, PIM rework or human approvals.

Reuse the [observer design](../.momotron/plans/observer-reliability/review.md) and [#6](https://github.com/dixson3/momotron/issues/6) tests. Track controller liveness, worker activity and substantive progress separately. A quiet test within its declared deadline warrants observation. A missed heartbeat warrants investigation. A timed-out probe produces an unknown state. None of these alone permits another dispatch. Limit probes per project and isolate blocking store access in cancellable subprocesses.

## Delivery and acceptance

| Stage | Change | Release evidence |
| --- | --- | --- |
| 1 · [#14](https://github.com/dixson3/momotron/issues/14) | Pass worker timeout through launch, packet, dispatch, receipt and adapter. Separate legacy controller and client deadlines. | Assert default and override in argv and receipts. Test invalid values, long workers, early waiter exit and restart with elapsed time. Keep old packets readable. |
| 2 · [#15](https://github.com/dixson3/momotron/issues/15) with [#12](https://github.com/dixson3/momotron/issues/12) | Add opt-in native driving for both `run` and `graph execute`. Keep legacy agent mode for compatibility. Include fresh final observation for [#13](https://github.com/dixson3/momotron/issues/13). | Exercise the public CLI on EDN and Ladybug. Close the client, run a long worker, honor a human wait, resume foreground OKF, replay one result, close hooks, publish and verify offline. Prove no controller model was prompted. |
| 3 · Recovery prerequisites | Implement the relevant observer, stop, identity and authority contracts from #6, #7 and #47. Keep #35-dependent transfers disabled until supported. | Kill at launch, claim, mid-write, after result, before submission and after PIM acceptance. Challenge stale tokens, forged owner identity, reordered events, PID reuse and stop racing launch. Demonstrate no duplicate writer. |
| 4 · [#49](https://github.com/dixson3/momotron/issues/49) | Add the optional local supervisor and runbook. Enable automatic replacement only for proven recovery paths. | Race two supervisors, restart the service mid-backoff, supersede a run, disconnect a store, answer once, exhaust the budget and stop during recovery. A second project must advance. Record probe latency, outage and recovery times, prompts, accepted digests and surviving children. |

Use a fake clock and scripted adapter in CI, then a bounded real acpx run against a disposable project. Extend [execution tests](../tests/test_graph_execute.py) and [lease tests](../tests/test_graph_lease.py). Replay the [#15 recovery case](https://github.com/dixson3/momotron/issues/15) with one prompt, one accepted digest, one guarded close and an identical second reply. Require archive verification after removing live controller state and service data. Keep local identifiers and credentials out of portable evidence. Retain sanitized launch, timeout, recovery and disposition records. Publication must exclude competing launches and use the same stop and ownership checks.

### Rollout and rollback

Record the selected mode and protocol version at first execution. Preserve existing agent runs and their pinned inputs. Avoid silently switching a live attempt between drivers. Opt Momorun into native execution after stage 2 passes, then compare repeated deliveries with the current mode before changing CLI defaults. Preserve the worker model selection. [#39](https://github.com/dixson3/momotron/issues/39) can govern any optional advisory role. Leave execution policy expansion to [#42](https://github.com/dixson3/momotron/issues/42) and concurrency to [#51](https://github.com/dixson3/momotron/issues/51).

Rollback starts by disabling new registrations and draining existing ones. Keep a compatible native executable for unfinished native runs. Select legacy mode for fresh launches where needed. Preserve receipts, unresolved attempts and store bindings. No automatic rerun, store rebuild, Git merge or publication follows a controller restart.

## Exit criteria for the Python implementation

Start with [#14](https://github.com/dixson3/momotron/issues/14) and [#15](https://github.com/dixson3/momotron/issues/15). Keep [#12](https://github.com/dixson3/momotron/issues/12) as the controller-loss regression and [#13](https://github.com/dixson3/momotron/issues/13) as the independent Ladybug waiter case. A completed direct run proves only the first part.

Before closing #49, publish a reproducible Python release and acceptance report. Record commit, plan revision, run IDs, store capabilities, adapter versions, budgets, expected outcomes and sanitized receipts. Run the scripted failure matrix on both supported local backends and a bounded real acpx delivery with the initiating client gone. Exercise two projects, a legitimate operator wait, service restart, recovery of a saved result, a deliberate stop and offline verification after worktree removal. Record terminal outcomes, verified child inventories, recovery times, escalations and any excluded conditions. Fail the release on silent failure, a repeated external effect, unauthorized acceptance or a missing decision record.

Pin those fixtures for [PIM’s consumer contract](https://github.com/dixson3/pim/issues/126) and [Momotron’s Rust controller](https://github.com/dixson3/momotron/issues/78). Keep operator choices, evidence and acceptance thresholds stable across implementations. This phase needs neither bpim nor Rig.
