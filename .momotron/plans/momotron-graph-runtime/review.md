# Momotron graph runtime proposal

Review [the implementation plan](plan.edn) alongside [the pim contract and probes](../pim-plan-contract/review.md). The user reviews and authorizes each implementation separately.

## Store and archive lifecycle

Create one unique Ladybug store when foreground planning begins. Store all namespaces for this run together. Copy the selected project guidance into it with its source identity, revision and rationale. Continuing the conversation, reopening a plan, or restarting the controller uses that same store. An explicit rerun receives a fresh run ID, a fresh store and a reference to the source plan revision. Each process invocation receives a run inside the active store.

```text
.momotron/plans/<plan>/
  plan.edn                     current issue-app definition for review
  runs/<run-id>/
    inputs/                    pinned plan, process definitions, roles, policy and tool versions
    store/                     single live writer authority, held by the pim store owner
    attempts/<attempt-id>/      packets, checked results and artifact files
    artifacts/                 published research, experiments, ADR and documentation evidence
    graph.edn                  full journal export at a recorded head
    result.edn                 outcome, graph DSN, head and digest, artifact DSNs and digests
```

`plan.edn` can change during planning. Snapshot each validated revision and pin execution to the selected digest. On completion or a terminal exception, stop new claims, settle pending submissions, record the terminal outcome and artifact index in the graph, export the full journal, verify files, then atomically publish `result.edn` last. An interrupted export resumes against that terminal head. The external manifest can hash the export without creating a circular digest. Resolve relative `file:` references against the manifest directory. Include files needed for offline review and omit credentials when collecting evidence. Retain the live store until the archive verifies. Provide distinct inspect, resume and explicit rerun operations.

## Processes and roles

| Definition | Steps and acceptance evidence |
| --- | --- |
| Planning | The foreground observer gathers scope, drafts the issue graph, optionally invokes research or experiments, then invokes validation. Edits produce a new revision. The observer presents the selected revision for discussion. |
| Validation round | A reviewer checks dependencies, criteria and consistency. A separate red-team role challenges the same digest. A bundled check verifies findings carry a subject and disposition. An exclusive gateway accepts, sends findings to revision, or reports exception. Revision starts a fresh round for both reviewers, up to the declared limit. |
| Research | Retrieve independent sources, assess, synthesize, critique, request bounded refinement, then publish a cited report and source references. |
| Experiment | State a hypothesis and acceptance measure, run a pinned tool in a bounded workspace, record inputs, versions and observations, then interpret the result. A negative finding is valid research evidence when the experiment ran correctly. |
| ADR sync | At the selected issue or epic boundary, compare decisions and accepted evidence with the ADR index, create or update records, verify links and status, and publish affected paths and digests. An evidenced no-change decision can succeed. |
| End-user documentation sync | Compare changed user-visible behavior with affected guides and examples, update them, run declared example and link checks, then publish the diff or a justified no-change result. |
| Execution | Select eligible leaf work, claim, dispatch, verify artifacts, run required completion hooks, then request guarded close. Treat epics as containers. Invoke the same ADR or documentation definition at as many distinct owners as the sealed policy selects. |

The process EDN owns sequencing, routes, bounded repetition, agent instructions or pinned role references, parameters, tool IDs, argv and accepted output shapes. Momotron resolves these against its bundled tool registry. For example, an ADR task can declare a Python index checker and bind the changed files from its predecessor's outputs. Verify the bundled code digest, invoke it with uv and structured argv, and record exit status, checked output and artifact digests. For a write action, give the tool a stable operation key and an inspectable postcondition so a retry after a lost acknowledgement cannot apply the edit twice.

Guidance resolution runs during planning. Prefer explicit plan selection over project defaults for optional rules. Distinguish `must`, `should` and `may`, report conflicts with mandatory constraints in the foreground, and persist why each hook was included or omitted. Seal exact owner, hook, definition digest, inputs and generation before executing. A policy edit creates a new reviewed revision. Start hooks after an owner's work and required children finish and before guarded close. Report failed outputs as evidence for rework.

Use separate named ACPX controller and worker sessions per plan run. The controller is the sole execution decision maker and submits validated graph mutations through Momotron. The worker receives an attempt-scoped packet and returns artifacts. A foreground observer periodically reads the controller heartbeat, current graph state and outstanding intervention requests. It presents questions and records answers against the request ID and generation. Persist the request before waiting so a disconnected observer can recover it. Default to automatic progress on valid checks and permitted actions. Explicit policy may require human decisions. Exhaustion, conflicting policy and unavailable permissions pause the affected work with a reason.

## Integration and acceptance

Build on `skills/momotron/scripts/momotron_lib/pim_backend.py`, `pim_convert.py`, `sessions.py` and `supervisor.py`. The optional backend already handles issue EDN, process runs, canonical submission contracts and checks. Today it coordinates separate document instances, and the default bundle runner owns ACPX dispatch. Reuse these tested contracts, replace per-file invocation coordination with the versioned pim operations, then make the normal planning and execution entry points use the graph. Keep an explicit legacy path for active YAML bundles. Convert supported definitions with a loss report, preserving originals. See [existing backend behavior](../../../docs/pim-backend.md).

Require the actual binding in integration tests. Extend `tests/test_pim_coordination.py`, `tests/test_pim_submit_contract.py`, `tests/test_pim_parity.py` and `tests/test_acpx_sessions.py` with an end-to-end run. Select ADR hooks for two epics and docs for one. Fail one hook, restart the controller, replay a worker result, revise the affected epic and reject stale evidence. Check that unrelated work can proceed. Restore the archive under a fresh owner and trace both epic closures to their distinct hook attempts and checked artifacts. Exercise the observer with automatic and configured human decisions. Gate the new default on this scenario and legacy resume coverage.
