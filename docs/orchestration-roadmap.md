# Momotron and Gas City orchestration

**Design direction · 27 December 2026, delivery order updated 31 December 2026** · [Delivery tracker #54](https://github.com/dixson3/momotron/issues/54)

Use the Python implementation to test how a controller and an observer handle an interrupted run. Require a separate demonstration of unattended supervision before porting the orchestrator to Rust. Later proposals cover embedding PIM, qualifying BDP, porting bpim, integrating the provider in Momotron, extending OKF and evaluating Rig. Keep local execution available throughout.

The two systems should be able to select the same kind of issue store, **bpim in server mode**, with full Beads Protocol (BDP) compliance and versioned Casefile operations. Each deployment selects its own orchestrator. A given run has one execution owner and one authoritative store for work. Neither orchestrator has to run inside the other.

## Historical comparison at Momotron 69d09a4

This historical baseline uses [Momotron 69d09a4](https://github.com/dixson3/momotron/tree/69d09a4), [PIM 98a48af](https://github.com/dixson3/pim/tree/98a48af), [bpim c7cb878](https://github.com/dixson3/bpim/tree/c7cb878), [Gas City 1.5.3](https://github.com/gastownhall/gascity/blob/v1.5.3/README.md), [Beads 1.4.0](https://github.com/gastownhall/beads/releases/tag/v1.4.0) and the [Gas City build pack](https://github.com/gastownhall/gascity-packs/blob/3b3b89f2011e06d84459aa7bea1552382f13930a/gascity/README.md). These are architectural observations. The proposed trial below defines how to measure delivery.

| Question | Gas City | PIM and Momotron |
| --- | --- | --- |
| Who turns a request into work? | A human, Mayor or planning workflow can create work beads. A convoy groups related work. | The foreground session develops a plan and drives validation. Reviewer and red-team packets evaluate the same revision. |
| What defines the procedure? | A [v2 formula](https://github.com/gastownhall/gascity/blob/v1.5.3/docs/reference/specs/formula-spec-v2.md) compiles into a workflow graph. The workflow can act on an existing work item or convoy. | A plan describes the proposed work. PIM mounts reusable process definitions and records invocations, occurrences, attempts and outcomes. EDN can represent several of these objects. |
| Who runs it? | A machine supervisor reconciles city sessions. A deterministic dispatcher advances control steps. Workers claim routed tasks. Packs supply roles and methods. | The [execution runtime](graph-runtime.md#execution-controller-worker-and-observer) launches persistent acpx controller and worker sessions per run. The foreground session observes and relays human decisions. |
| How does it scale? | Role pools and dependency-driven dispatch can run independent assignments concurrently. Session providers include tmux and ACP. | Independent work can be ready together. The standard graph runner uses one worker per run. Native PIM processes at that revision reject parallel splits. |
| What happens after a crash? | Reconciliation and [orders](https://github.com/gastownhall/gascity/tree/5618ef7125124542c1765d6cfe50dfcd975b126a/internal/bootstrap/packs/core/orders) can restart sessions, recover abandoned claims and flag repeated failures. Recovering uncommitted work needs separate handling. | Controller leases fence old owners. Pending submissions and saved replies support replay. At this revision a replacement controller needs a new prompt. Observation by itself does not restart it. |
| What can a human verify? | Operators can inspect queues, sessions, events, mail, gates and costs across projects. Evidence quality depends on the chosen workflow. | A reviewer can inspect the HTML plan and comments, policy decisions, generation-specific completion guards and a [verifiable run archive](graph-runtime.md#record-results-and-replayable-provenance). Local comment attribution alone establishes no approval authority. |

The operational difference is easiest to see when a worker finishes just before its controller dies. Someone has to notice the stopped controller and replace it. The replacement also needs to know whether the work already succeeded. Gas City gives us a model for the first problem. Momotron’s attempt records and PIM’s replay checks address the second. If the worker opened a pull request, the replacement must inspect the remote before trying again. One accepted result alone cannot guarantee one external effect.

## Local implementation at d055d88

This checkout has a [native Python controller](graph-runtime.md#execution-controller-worker-and-observer) and an acpx worker by default. Momorun selects agent mode explicitly and pins its chosen model for both sessions. A private launch grant or native receipt, the current controller token and the run generation guard writes. A surviving writer keeps its turn. The operator waits for release and the runtime validates deadline, completion and artifact evidence before accepting a result. Execution can settle a lost acknowledgement by digest. A missing receipt or ambiguous effect can require operator investigation. Reopening the store alone leaves pending work in place.

A [per-run watch](graph-runtime.md#watch-a-single-run) can inspect the latest eligible run, bound its probes, mark gaps and persist handoffs. Observer takeover replaces the timer. An authorized controller must still consume the event. A hard stop revokes the generation before process cleanup. The operator reconciles shutdown, explicitly lifts the fence and separately starts eligible work. Terminal publication seals observation. These paths have [authority tests](../tests/test_write_authority.py), [recovery tests](../tests/test_surviving_dispatch.py), [watch tests](../tests/test_observer_watch.py) and [incident tests](../tests/test_observer_incidents.py).

The [optional Python service](local-supervision.md) supervises explicitly registered native runs across worktrees. It observes projects independently, checks ownership before replacing lost controllers and escalates exhausted restart budgets. The per-run watcher remains available on its own. Issue references below identify design dependencies at the cited revisions. The table makes no claims about live tracker status.

## Proposed responsibilities

A **Casefile** identifies the original request across revised plans, execution runs and handoffs. A plan can change after a failed test without erasing the evidence that justified the change. A new approval must identify the revision it covers.

| Component | Responsibility |
| --- | --- |
| Optional Momotron service | Track registered runs, reconcile desired and observed state, recover controllers within a retry budget, schedule workers, notify operators and respect deliberate stops. |
| Per-run controller and workers | Select the next legal step, issue attempt-scoped assignments, execute tools, reconcile external effects and submit evidence. Keep execution decisions with the run controller. |
| PIM | Define executable plan and process semantics, valid results, invocation identity, replay and guarded closure. Supply fixtures an adapter can run against different stores. |
| bpim | Authorize work and human decisions, recheck eligibility during claim, fence stale acquisitions and commit accepted outcomes with their evidence. Serve versioned Casefiles and verified archives. |
| Gas City, in its own deployment | Use its supervisor, dispatcher, roles and formulas. Bind the rig to a qualified bpim server through the supported storage interface. City-internal coordination can remain local. |

### Three separate compatibility checks

1. **BDP conformance.** Prove the mandatory protocol and every advertised capability against a pinned specification and independent wire tests. Publish the coverage and exclusions.
2. **Casefile semantics.** Prove that revisions, access grants, decisions, results, receipts and archives survive races and restarts. The [prototype](https://github.com/dixson3/bpim/blob/c7cb878/README.md) at that revision offers a subset of Core reads and its own workflow routes. Its [adapted task fixture](https://github.com/dixson3/bpim/blob/c7cb878/docs/issue-3-definitions.md#momotron-adaptation) omits the original result schema and output projection. Acceptance requires the original behavior.
3. **Gas City server compatibility.** Test the actual client and provider versions. The [Beads HTTP and BDP surfaces](https://github.com/gastownhall/beads/blob/d021f43ba/engdocs/design/bdp.md) differ. Discover the supported interface when this work starts. Fail early when an operation is missing and never silently create a second issue store.

## Delivery order

| Stage | Work and exit condition |
| --- | --- |
| 1 · Python reference | [RFC 1](./independent-controller-proposal.md) uses existing implementations of worker deadlines, direct execution and surviving dispatches (#14, #15, #12). Retest [worker completion #84](https://github.com/dixson3/momotron/issues/84), including [Ladybug observation #13](https://github.com/dixson3/momotron/issues/13). Preserve [authority #7](https://github.com/dixson3/momotron/issues/7) during [observer recovery #6](https://github.com/dixson3/momotron/issues/6). Retain [worktree identity #47](https://github.com/dixson3/momotron/issues/47) and the [service delivery tests](../tests/test_supervisor_public.py) from [#49](https://github.com/dixson3/momotron/issues/49). Carry the five [recovery regressions](https://github.com/dixson3/momotron/issues/84#issuecomment-8139690415) into PIM #126 and the Rust port. |
| 1a · Momorun delivery | Extend [PIM #126](https://github.com/dixson3/pim/issues/126) with the [parent recovery fixture](validation/momorun-parent.md). Then prove the [delivery procedure](momorun-delivery-proposal.md) in [Momotron #102](https://github.com/dixson3/momotron/issues/102). End the chat after child completion. Recover from the case ID, confirm one landing, verify retained evidence and finish cleanup. Preserve any held predecessor and its authorized continuation. |
| 1b · Python contracts | Use the [#104 decision guide](adr/README.md) and [functional specifications](specs/README.md) for the #78 parity baseline. Apply [#103](https://github.com/dixson3/momotron/issues/103) to changes across all three projects. |
| 2 · Rust and embedded PIM | [RFC 2](./rust-orchestrator-assessment.md) uses the Python run and delivery evidence from #49 and #102 alongside the PIM contract suite. Qualify the [controller #78](https://github.com/dixson3/momotron/issues/78), then [supervision and operator parity #79](https://github.com/dixson3/momotron/issues/79). |
| 3 · Provider and common behavior | The [Rust BDP baseline](https://github.com/dixson3/bpim/issues/6) is available. Qualify the [Casefile extension](https://github.com/dixson3/bpim/issues/7) independently. Carry that evidence and #79 into [bpim #9](https://github.com/dixson3/bpim/issues/9), then qualify [shared PIM functionality](https://github.com/dixson3/pim/issues/128) against the delivery fixtures under [RFC 3](./pim-bpim-convergence.md). |
| 4 · Momotron integration | Connect [#50](https://github.com/dixson3/momotron/issues/50) to the qualified contract. Pass the [original story](https://github.com/dixson3/bpim/issues/5) with a real provider and verify the evidence offline. |
| 5 · Remaining OKF workflows | Preserve #66 and #67 in the proposed sequence. Evaluate [#68](https://github.com/dixson3/momotron/issues/68) with exploration #70 and checks #72. Complete all nine workflows and the installed walkthrough. |
| 6 · Rig | [#80](https://github.com/dixson3/momotron/issues/80) would compare one optional read-only Rig worker with acpx. Demonstrate guarded tools, checkpoint recovery and a working deployment without Rig. |

### Wider orchestration work

[Issue #105](https://github.com/dixson3/momotron/issues/105) tracks how to return a defect to an authorized owner when the successor must preserve the predecessor’s accepted files. Keep the original acceptance and any separately authorized continuation distinct in #102.

Use the single-delivery path of [#52](https://github.com/dixson3/momotron/issues/52) and the [review in #56](https://github.com/dixson3/momotron/issues/56) for #102. Carry the local proof into [child mediation](https://github.com/dixson3/momotron/issues/89) and [software workflow packaging](https://github.com/dixson3/momotron/issues/90). The first proof can proceed independently of the wider [generic workflow proposal](https://github.com/dixson3/momotron/issues/85).

Retain [role pools](https://github.com/dixson3/momotron/issues/51), [native joins](https://github.com/dixson3/pim/issues/127), [serialized integration](https://github.com/dixson3/momotron/issues/52) and [operator views](https://github.com/dixson3/momotron/issues/53) for the workforce comparison. Exercise them before claiming parity. Use that comparison to prioritize [Gas City server qualification](https://github.com/dixson3/bpim/issues/8). The comparison has separate acceptance criteria and does not gate the OKF restart.

## How to judge parity

Give both systems the same request, source revision, acceptance checks and comparable model and concurrency budgets. Run two independent changes that fail together. Require a human-approved amendment, retest, integrate and inspect the final evidence offline. Include local Momotron, supervised Momotron on bpim and Gas City on its native store. Repeat with Gas City on bpim once qualified.

Measure time to recovery, unattended completions, throughput, cost per accepted change, human interventions and the time a second operator needs to identify the next safe action. Set thresholds before running the comparison. Report each injected failure separately, including competing claims, a stale answer, a lost acknowledgment and a service restart. A run that accepts stale evidence, repeats an external effect, bypasses approval or loses the deciding evidence fails the exercise regardless of its speed.
