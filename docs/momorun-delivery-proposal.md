# RFC · Make Momorun delivery resumable across sessions

**Proposed design, 31 December 2026** · [Implementation #102](https://github.com/dixson3/momotron/issues/102) · [Momotron baseline](https://github.com/dixson3/momotron/tree/0e0c2e1a4396c412e29375fcfcd305c9d3f374f1) · [Casefile RFC](https://github.com/dixson3/pim/issues/125)

Give each delivery a stable Casefile ID and run a versioned `deliver-issue` EDN process against it. Start the process before creating a worktree. Keep it open through integration, retention, cleanup and handoff. A Momotron plan run is one child of that process. A fresh session should be able to answer **what has been delivered, what remains, and who may act next** using the case ID alone.

## What happened

The [Momorun skill](../skills/momorun/SKILL.md#deliver-the-milestone) already assigns integration and cleanup. The [launcher](../skills/momorun/scripts/execute) hands control to a detached agent controller. The [progress helper](../skills/momorun/scripts/progress) observes a single plan run. The [local service](local-supervision.md) supervises registered native runs. None of those entry points owns the remaining delivery work when the conversation ends.

| Observed delivery | What a new session needs to know |
| --- | --- |
| [#47](https://github.com/dixson3/momotron/issues/47) | `worktree-identity/20261230-01` recorded its archive at 18:16 UTC. [Corrections](https://github.com/dixson3/momotron/commit/ed90575) followed at 18:30. After a separate integration request, [the merge](https://github.com/dixson3/momotron/commit/f15ea09) reached the target and GitHub closed the issue at 20:09. The archive verified with zero drift. Its index contained no remote delivery record. The case still needed the corrected commit, the tested merge and cleanup receipts. |
| [#49](validation/local-supervision.md) | `supervisor/20261230-01` stopped at five of seven tasks. The `matrix` attempt lacked completion evidence. An authorized continuation preserved [the partial work](https://github.com/dixson3/momotron/commit/71d9a36), completed verification separately and [integrated](https://github.com/dixson3/momotron/commit/0e0c2e1). The original child remains held. The case needs both histories and the decision connecting them. |

Both runs have the same date-based run ID. The plan name, revision, project, store UUID and checkout binding matter. Neither issue closure nor the last child status can establish delivery. The earlier #47 handoff also lost the operator's intent to integrate automatically. Capture that instruction when accepting the request.

## Ownership

| Component | Owns |
| --- | --- |
| Momorun skill | Collect the objective and authority, select the pinned delivery procedure, start or reattach by case ID, present progress and relay authorized decisions. |
| Momorun EDN package | Required steps, their order, allowed outcomes, decisions, bounded correction loops and completion criteria. Keep the delivery procedure independent of the issue-specific plan. |
| Momotron controller | Drive the next legal occurrence, recover unfinished work, dispatch roles and trusted tools, check evidence and settle the result. A local controller can progress without a chat session. |
| PIM or a qualified Casefile provider | Persist identities, invocation bindings, attempts, waits, accepted outcomes and evidence. Guard transitions and release successors. Each fact has one authoritative writer. |
| Existing software plan run | Own its review rounds, implementation attempts, control generation, worker evidence, interventions and archive. Parent authority never substitutes for a worker release or a child approval. |

The procedure is reusable. A case is one request to deliver a change to a particular repository and target. Multiple revisions, worktrees and child runs can serve it. An intentional second delivery of the same issue gets a new case ID. A requested sequence links cases by verified predecessor receipts and rechecks live blockers before starting each successor.

## Delivery procedure

```text
Case D49   Deliver the issue to the agreed target
  ├─ Prepare checkout and pin the procedure
  ├─ Run software plan A                   held, evidence preserved
  ├─ Resolve remaining work                operator decision recorded
  ├─ Verify continuation B                 accepted against the original criteria
  ├─ Integrate and confirm                 tested merge, remote ref, issue state
  ├─ Retain evidence for A and B           both copies checked
  └─ Clean up and record handoff           case can close
```

This sketch applies the proposal to #49. A successful first run skips the continuation route. A hold suspends automatic progression until the authorized decision and evidence are present.

At intake, freeze the objective and acceptance criteria, issue identity and revision, repository and target ref, procedure digest, policy source, permitted actors and required end state. For this repository the standing instruction is tested direct integration, push, remote and issue confirmation, retention and cleanup. Record deployment and its verification when requested or required by project policy. Another project may require a PR or authorize only a proposal. The stored choice distinguishes an open PR from a requested merge. Recheck authority before each effect. An updated policy may restrict an old grant. Expanding it requires an explicit decision.

| Step | Evidence that permits advancement | If interrupted or blocked |
| --- | --- | --- |
| Prepare | Fetched base, named branch and registered linked checkout bound to the case | Reuse only the matching registration. Preserve an unexpected checkout. |
| Plan and validate | Pinned revision, independent Astra verdicts and dispositions from Momotron | Resume the existing assignment or revision round. Keep verdicts private until both arrive. |
| Execute | Exact child binding, Sol pin, original controller mode and verified result | Observe the same run. Route a live writer, a human request and an evidence hold separately. |
| Verify and review | Independent public checks on a specific commit and the [post-implementation review](../skills/momorun/SKILL.md#post-implementation-review), including follow-ups and remaining gaps | A failed criterion opens a bounded correction on the case. Bind a new assessment to the changed commit. |
| Preserve child evidence | Publish a successful child with drift refusal and verify its explicit archive path. Record any later corrective commits separately. | Keep a held child's original evidence intact. A continuation needs a separate decision and acceptance record. |
| Integrate | Serialize on repository and target. Test a detached merge against a freshly fetched base. Bind the source, base, tested commit, tree and checks. | On target movement rebuild and retest. Invalidate approvals whose subject changed. Resolve conflicts through the correction route. |
| Confirm delivery | Record actual remote commit or merged PR, issue state, any required deployment and its public checks | Reconcile each missing receipt against the external system. A closed issue alone cannot satisfy this step. |
| Retain and clean | Verify retained records in primary storage, then remove only owned, eligible worktrees and merged branches. Record each result. | Leave uncertain or dirty resources intact. Report `integrated, cleanup pending` with the exact obstacle. |
| Handoff | Store the final report, links, limitations, unresolved proposals and next eligible milestone. Verify the case can be read after cleanup. | Resume the missing report or check. Starting the next issue requires its own authority. |

A completed delivery requires evidence for every required outcome on its current subject. A skip needs a policy reason or a scoped operator decision. Cancellation, failure and a hold are distinct from success. Even a cancelled case can owe preservation or cleanup. A case waiting for review or a decision releases worker capacity.

**Two different publications matter.** [Run publication](../skills/momotron/scripts/momotron_lib/graph_record.py) seals execution evidence. A completed retry returns the stored result. The delivery process separately proves the live Git outcome. When policy requires verified remote publication, perform that child publication only after its exact expected commit is visible remotely, with the required HEAD and accepted bytes. A later merge or fix gets its own evidence. Never relabel a sealed archive as covering later bytes.

## Restart without the original conversation

The proposed #102 transfer would carry the original scope, capability declaration, exact base and candidate digest, independent #56 findings, environment, commands, decision links and test results. Include exclusions, owners and follow-up IDs. The incoming session would compare the actual diff and operator surface again. It could reuse an acknowledgement only for identical inputs. Any correction, rebase or integration would reopen affected checks before delivery. The current [review procedure](../skills/momorun/SKILL.md#post-implementation-review) applies today.

Store the local case under the primary project's ignored state root, for example `.momotron/state/momorun/run/<case-id>/`. Reserve the key, check Git exclusion and pin the canonical root. Worktree-private Git directories disappear during cleanup. Copy assignment pins and receipts needed for recovery into case storage as they are created. Keep the procedure definition in version control and private execution records out of it.

The local parent graph owns delivery obligations. Existing child stores retain their execution facts. Bind each child by case, parent occurrence, generation and input digest to its project, plan revision, state base, run ID, store UUID and workspace identity. Keep links and verified outcomes in the parent. Avoid copying a writable child graph. A disposable index may help find open cases. Rebuilding it must leave the next action unchanged.

A deterministic driver runs until a real wait, a hold or a terminal outcome. On each start or wake it does the following.

1. Reopen the pinned procedure and store. Check the case generation, execution owner, stop state and applicable permissions. A second driver can observe. It must acquire current ownership before acting.
2. Inspect already claimed occurrences, outstanding child starts and unresolved external effects **before** selecting ready work. An empty ready list can mean a parent is still awaiting settlement. The [local PIM experiment](validation/momorun-parent.md) reproduced this state across fresh processes.
3. Reconcile each pending operation. Recover its existing child or external result, validate the subject and evidence, then submit the same outcome for the same attempt. Preserve uncertainty as a hold. A retry of the same operation keeps its identity. An intentional correction creates a new subject or generation.
4. Claim the next eligible occurrence. Persist the attempt and any effect intent before dispatch. Commit the accepted outcome, evidence references and successor eligibility together. Derive status and reports from those facts.

For a same-store process, use [PIM invocation bindings](https://github.com/dixson3/pim/blob/98a48af/crates/pim-app/src/invoke.rs#L6-L42). Today's software plans allocate their own stores. That boundary requires an adapter that persists a unique start request, binds it to the allocated child before dispatch and can look it up after a lost reply. If allocation cannot be proven, stop for reconciliation. Never infer the child from `latest` or launch a second run on timeout.

Use a foreground driver for the first test. The normal delivery command should detach a local parent controller so closing the chat leaves authorized work running. Persist the awaited child or decision and the next check time before yielding. Treat a notification as a hint to reread state. A bounded poll covers missed notifications. When a role requires an interactive harness, expose a pending assignment and its exact subject. Recovery after the driver itself dies requires explicit resume or an optional supervisor. Register only the parent for that supervision. Preserve Momorun's agent child mode and its separate launch authority.

## External effects and exceptions

Use one operation identity per case, occurrence, generation, effect and reviewed subject. Record the precondition, intended result and authority before acting. A receipt records what was actually observed. Git and the case store cannot commit atomically.

- **Push or PR.** Recheck local and remote bases, then use a conditional update or the project's PR workflow. On a lost response, inspect the exact ref, PR and merge identity. If the expected commit is present, record it once. If the target advanced, distinguish a proven earlier landing from an unintegrated change. Retest a new candidate when necessary. Hold ambiguous history. Never force the target back.
- **Retention and cleanup.** Reserve an exclusive destination. Verify ignored and untracked status before and after copying. Compare the entire record and run offline verification for a published child. For a parked child, verify the preserved bytes, patch, untracked files and original hold separately. Reuse a destination only with a matching reservation and content proof. Recheck branch tip, ancestry, checkout registration, cleanliness and process inventory immediately before removal. A missing worktree without evidence of authorized removal requires investigation.
- **Operator decisions.** Bind request ID, generation, actor, options and scope to the affected subject. A retry budget cannot resolve missing completion. When explicitly authorized, preserve the held run, account for uncertain effects, then link a new execution or independently verified continuation to the unmet criteria. Only the replacement evidence may satisfy those criteria. The original hold remains visible.

## Operator experience

Proposed CLI, shown for a session that has lost all prior context. `momorun` remains the skill. The new verbs belong to Momotron.

```text
momotron delivery start --issue dixson3/momotron#47 --target origin/main
momotron delivery list --open
momotron delivery status CASE --json
momotron delivery resume CASE
```

`start` resolves the authorized project policy and returns the case ID before work begins. Repeating the same start request recovers its case. A read-only status response after a push might show the following.

```text
Case         D47    dixson3/momotron#47    origin/main
Child        worktree-identity/20261230-01    published
Delivery     integrated    f15ea09    remote and issue confirmed
Remaining    retain archive, remove worktrees, delete branch, record handoff
Next         verify retained copy    delivery controller responsible
Decision     none
```

This is an illustrative intermediate state. A real status response also identifies the last verified evidence, its freshness, any decision request and the safe resume command. Starting the skill should list matching open cases before offering a new delivery. On multiple matches require an explicit selection. Progress reporting and the final answer use the case outcome. A child completion can never generate a delivery-complete report by itself.

## Implementation order

1. **Prove one local delivery.** Start with a single issue, local PIM, one linked checkout, a disposable bare remote and a scripted child. Kill the driver after child success, after remote update and after retention. Resume from a clean session using only the case ID. Require one child, one landing, preserved evidence, safe cleanup and a verifiable handoff. Rehearse #49 separately with a held child and an authorized continuation. Include target movement and an unrelated dirty checkout. Reuse existing Git and recovery tests.
2. **Package the procedure.** Use the [generic EDN runtime RFC](https://github.com/dixson3/momotron/issues/85), [tool effects](https://github.com/dixson3/momotron/issues/87), [human waits and child invocations](https://github.com/dixson3/momotron/issues/89) and [software workflow](https://github.com/dixson3/momotron/issues/90). Use [#52](https://github.com/dixson3/momotron/issues/52) for integration, [#56](https://github.com/dixson3/momotron/issues/56) for review and [#53](https://github.com/dixson3/momotron/issues/53) for presentation. Keep the first proof small enough to inform [PIM #126](https://github.com/dixson3/pim/issues/126) and [#132](https://github.com/dixson3/pim/issues/132) before porting the behavior.
3. **Run the same story on a shared Casefile.** The [worktree scenario](https://github.com/dixson3/pim/blob/98a48af/docs/casefile/worktrees.md) already calls for distinct merge and cleanup outcomes. Map one case to one authorized scope, delivery and plan to pinned invocations, amendments to linked revisions, and receipts to evidence. [bpim already models invocations](https://github.com/dixson3/bpim/blob/afc1312/src/workflow/instances.rs#L20-L73) and [commit-bound evidence](https://github.com/dixson3/bpim/blob/afc1312/src/workflow/execution.rs#L63-L105). [BDP conformance](https://github.com/dixson3/bpim/issues/6) is complete. [Casefile authorization and replay](https://github.com/dixson3/bpim/issues/7) remain open. Follow [#50](https://github.com/dixson3/momotron/issues/50) for explicit provider selection and [bpim #5](https://github.com/dixson3/bpim/issues/5) for independent acceptance. Keep the selected provider authoritative. A disconnected client must never silently create another case.

The first release criterion is simple. End the initiating session immediately after implementation. An authorized replacement must finish the requested delivery or explain the precise remaining gate without reading the original conversation.
