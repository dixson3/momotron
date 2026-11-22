# Observer incident and proposed supervision process

## What happened

On November 22 the Momotron tools worker exceeded its 7,200-second ACPX turn timeout. A relay delivered the terminal event and the controller subsequently verified the changes and accepted them at `117bc11`. Later the controller accepted foreground planning at `4d80fb8`. At the operator's stop, policy edits and tests were still present in the worktree. These observations establish progress on either side of a timeout. The evidence does not identify a deadlock.

The observer checked the controller and worker streams every 30 seconds and coalesced filesystem notifications over five seconds. It logged state transitions. An open turn with a silent child retained its `active` classification. A long gap in the log could therefore represent ordinary work, stalled verification, or a stopped observer. The foreground also used unbounded subagent result waits while the operator wanted an immediate status check or stop. A monitoring agent hit its repeated-call limit earlier in the run. At shutdown a polling shell outlived its watcher and needed separate termination. The controller's durable item evidence proved more informative than ACPX connection status. See [execution evidence](../momotron-graph-runtime/runs/20261122-01/evidence/planning.md).

On the resumed run, the heartbeat jumped from 15:31:23 UTC to 15:46:58 UTC. The worker log advanced in the latter minute. The cause of the gap is undetermined. Include host sleep, scheduler suspension and a hung probe in the watchdog tests. On wake, persist the missed interval and reconcile graph state before dispatching recovery.

## Proposed formula

Implement a reusable process definition with `observe → classify → decide`. Persist its observations in the plan run. Each observation is a finite invocation with a deadline. A host timer starts the next observation while the execution generation remains live. The foreground reads the latest observation immediately and remains available for conversation. The controller owns dispatch and acceptance. The worker reports results under a fenced attempt identity. A bundled deterministic probe collects measurements. An observer agent interprets ambiguous cases and presents requests for human judgment.

| Condition | Decision and evidence |
| --- | --- |
| Graph frontier, attempt result, meaningful artifact or test checkpoint advances | Record the work item, source, last progress time and evidence reference. Renew the next observation deadline. |
| Turn open, no milestone for five minutes | Inspect the owned child, current test, its output and declared deadline. Record `checking`, `waiting` with a reason and deadline, or `suspected_stall`. CPU use and transcript traffic alone establish liveness only. |
| Worker terminal, controller idle | Reconcile the cursor with pim. Deliver one wake-up keyed by generation, attempt and event. Recover a lost acknowledgement by rereading the graph. |
| Verification failed or stopped | Capture the last test and outcome. The controller chooses bounded rework or raises an intervention. Reconcile any still-running verification before launching another. |
| Observer heartbeat missed | Foreground status reports stale observation age immediately. A separate host watchdog restarts a single observer lease from its saved cursor and records the gap. |
| Stop requested | Persist the stop fence first. Revoke dispatch and wake-up permissions, cancel owned turns and children, join monitors, and inventory survivors. Keep evidence. Resume requires an explicit new generation. |
| Publication requested | Verify terminal graph state, accepted checks, artifact digests and the actual remote head. Emit a terminal observation and retire the timer. |

Proposed defaults are a 30-second heartbeat and five minutes of silence before diagnosis. Make them configurable per process and give mechanical checks explicit deadlines. Include observation time, last actual progress, evidence, last controller decision, current attempt, outstanding intervention and next check in the operator-facing status. Use monotonic clocks for timeouts and UTC for display. A stop racing a queued recovery must win at the controller's claim boundary.

## Delivery and verification

[plan.edn](plan.edn) is the subsequent implementation plan. Exercise it with a fake clock and scripted ACPX event stream, followed by one real bounded ACPX smoke run. Reproduce open-but-silent turns, long healthy tests, missing and duplicated terminal events, a crashed observer, stop during recovery and restart with stale replies. Verify prompt responsiveness during observation and collect the final process inventory. This proposal builds on the current graph runtime's execution and result records.
