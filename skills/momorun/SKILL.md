---
name: momorun
description: Deliver an issue or a sequence of milestones in isolated Git worktrees with Astra planning and independent reviews, Sol implementation, and progress reports to the overseeing session. Use when the operator requests this delivery workflow.
compatibility: Requires the Momotron skill and its compatible PIM binding, Git, Bash, uv, pi, acpx, and access to the selected models.
---

# Momorun

Use the installed `momotron` skill for the plan lifecycle, packet contracts, operator gates, recovery and archive verification. Resolve the helpers below relative to this `SKILL.md`. They use the sibling `momotron/scripts/momotron.py`; set `MOMOTRON_CLI` to its absolute path for a different install layout.

## Assign the work

Ask which behavior or decision changes and where to verify it. Name capabilities, design records, specifications, public tests and operator guidance at intake. Include fixes, migrations, configuration and documentation. A harmless edit can cite the exact diff and its limited effect in one line. Use the target project’s own vocabulary and checks.

- Start each delivery on a named branch in a linked worktree based on the fetched target. Give every agent the absolute worktree path. Resume an existing delivery in its original worktree so its live run store is available.
- Set `MOMORUN_DIR` to this installed skill's absolute directory. For each new planning assignment, each revision, each independent review and each red-team assignment, run `astra_model=$("$MOMORUN_DIR/scripts/select-model" astra) || exit 1`. Set pi's `model` explicitly to the exact returned ID (`$astra_model` after expansion) and record it with the assignment before dispatch. Reuse that ID on retry or resume. Resolve afresh for each new assignment. Stop on selection failure or an unavailable pin.
- Plan one milestone at a time. Pin prerequisite milestones by commit and run ID. Group work that shares behavior, fixtures and one acceptance outcome. Record the evidence and impact before splitting for a dependency, ownership, material risk, an independently acceptable outcome or failure recovery. For a design decision, put the proposed answer and supporting source evidence in the plan for review.
- Give the review and red-team packets to separate, fresh Astra sessions. In pi, set `model` explicitly and leave `inherit_context` off. Give each reviewer its own packet with the same pinned revision, original objective, acceptance criteria, operator limits, evidence and prior-round dispositions. Keep the current verdicts and findings private until both are submitted. Record the reviewing model in each result summary. Each blocker needs a concrete failure with a reproduction or traceable evidence, the affected criterion, operator limit or material risk, and the smallest sufficient fix. Keep preferences and speculative hardening advisory. Reopen settled findings only when new evidence changes the disposition. When both verdicts accept and no blocker is open, keep advisory findings as notes on the accepted revision.
- Once Momotron reports the revision validated, launch from the delivery worktree with `"$MOMORUN_DIR/scripts/execute" PLAN "$PWD"`, using a fresh linked worktree for each new delivery. After checking the worktree, the launcher calls `"$MOMORUN_DIR/scripts/select-model" sol` once and passes the returned ID as `--model` to `graph execute --controller agent` for both pi controller and worker. Both the controller turn and each worker attempt have a 3600-second budget. A failed selection stops dispatch. Record the ID from the worktree Git directory’s `momorun-sol-<plan hash>` file with the run. Repeat the same command with the same plan name in that worktree for recovery. It reuses the saved ID even if the catalog changes. Use a fresh worktree for a new assignment reusing a plan name. Its transport records the prompt exit status and discards raw prompt output, including stderr. Structured results and acknowledgements remain available in the run.

For example, if `"$MOMORUN_DIR/scripts/execute" demo "$PWD"` pauses for a resolved decision and a newer Sol appears, after [checking the original launch](#same-run-recovery), rerun `"$MOMORUN_DIR/scripts/execute" demo "$PWD"` in the original worktree. The saved ID still applies to both sessions. For a new validated plan in its own delivery worktree, `"$MOMORUN_DIR/scripts/execute" next "$PWD"` selects the newer Sol.

For worker prompts the transport passes JSON-RPC stdout privately to Momotron's waiter when
`MOMOTRON_WORKER_RPC=1` and `MOMOTRON_PROMPT_ROLE=worker`. Preserve the exit status and suppress stderr.
Controller prompts log status only. Use the current prompt's challenge and writer release instructions
on every turn, including reused sessions.

A named acpx session may keep its environment across launches. Use only the current controller's private stdin instructions for step, dispatch and close. Keep that grant out of worker prompts and logs. Transport labels select output handling. They confer no graph permissions. On refusal use the selected run's `graph observe` and `sessions/write-denials.jsonl` to check the operation, launch and attempt before resuming. Leave a parked writer or an evidence mismatch for operator review. Same-UID commands can read credentials and change stores, so run only trusted local tools.

## Report to the overseeing session

The session that accepted the delivery owns progress reporting. When periodic monitoring is requested, use the requested cadence, defaulting to five minutes. In pi, schedule one read-only, one-shot agent from that session. Before a run exists, report a concrete planning or review checkpoint. During execution, have the agent call:

```sh
"$MOMORUN_DIR/scripts/progress" WORKTREE PLAN RUN_ID
```

The helper passes through `graph observe --compact --expect-run RUN_ID` JSON. Both normal progress and blocked-human observations exit successfully. Superseded runs exit 13 with expected and actual run IDs, and observation errors retain their CLI status.

For a recovery hold, report `recovery.owner`, `attempt`, `reason`, `evidence` and `next_action` together. Pause launch automation and bring the worker and tool effects to the operator. Preserve edits and receipts. Wait for a live dispatch. After independently verified restoration use the [same-run recovery commands](#same-run-recovery) only on explicit operator instruction.

Relay the current owner, closed-task count, controller health and pending decisions. Keep the run ID and timer ID with the delivery so a resumed session can find the existing timer. Rearm after each report while work continues. Stop at completion, cancellation or an operator gate. Discard late reports from superseded runs. If the host cannot schedule a session notification, tell the operator which updates it can deliver.

When a separate per-run `graph watch PLAN --run ID --workspace DIR` is active, progress reads its snapshot. Check age and freshness before reporting progress. On unknown status inspect `graph observe PLAN --run ID --snapshot` and the watcher before any relaunch. An authorized `graph stop PLAN --run ID --hard` fences queued actions. Inspect the returned shutdown inventory and preserve unresolved effects for the operator.

### Same-run recovery

The launcher detaches. Detached exit 0 confirms launch only. Both controller and worker prompt budgets are 3600 seconds. A caller timeout leaves execution live. Use the launch ID to check the original receipt before a second invocation. A completed waiter release still needs result validation.

Before any same-run launch confirm no prior controller or writer remains. Keep the original project, canonical checkout, plan, store, run ID, agent mode, pi adapter and saved Sol ID. Run helpers in the original worktree. From another directory supply the original `--project` and `--workspace` explicitly on execution. Workspace otherwise defaults to project root. Inspect the launch receipt and `graph observe PLAN --run ID --project PROJECT`, even after a wait timeout. Wait for live writers, including a surviving dispatch. Check packet, launch, attempt, timely completion, writer release, digests and pending acknowledgement. Preserve uncertain edits and receipts with the operator. A hold requires independent proof of safe restoration and explicit permission to recheck.

* Exit 11 can have no open request. Inspect agent `observe.interventions` and fresh observation. Filter intervention history to open records. Relay only the operator’s listed choice for a current request via `graph answer PLAN --project PROJECT --run ID --request R --generation G --choice C --actor NAME`. Inspect rejected gates, verification uncertainty and holds without inventing an answer.
* Exit 12 can be a running prompt. For an OKF foreground attempt use `graph okf-context` then `graph worker-reply` with the exact attempt, project, run and checkout. Keep manual controller steps for unsupervised work. After replies and operator decisions explicitly continue execution.
* `graph resume` verifies pins and store. For a hard stop, check `shutdown.complete`. Reconcile gone receipts and effects, wait for live writers and resolve unknown identities. Confirm the run is latest, nonterminal and has no unsettled writes. Require complete shutdown, eligibility and operator approval before `graph control-resume PLAN --project PROJECT --run ID --control-generation G --workspace DIR` with the stopped generation. This lifts the fence only.
* Confirm the latest run still matches before reusing the launcher. To settle a missing acknowledgement on an eligible older run, keep the launcher's transport and timeouts and explicitly select `graph execute PLAN --project PROJECT --run ID --workspace DIR --controller agent --acpx-agent pi --model SAVED_ID --wait`. Direct execution defaults to claude. The latest-run shortcut uses configured `acpx.agent`. Always use the saved Sol pin.

## Post-implementation review

For #56, give an independent reviewer the acceptance criteria and actual base and candidate. Have them compare the complete diff and observed command, API, defaults, errors and configuration with the claim. Inspect examples, diagrams, generated downloads, upgrade and release evidence. Require a link or a supported reason for each unaffected area. Block uncovered behavior and unsupported exemptions. Treat taste as advice. Reuse proof only for identical inputs. Repeat affected checks after a fix, rebase or integration.

Immediately after independent public verification of every delivery, including a single issue, the overseeing session answers two questions before choosing or dispatching further work.

1. What did implementation or testing leave unfinished? Compare the actual diff, public behavior, tests, review findings, workarounds and limitations against the original issue and pinned plan. Keep unmet criteria on the current delivery, hold completion and fix and retest them. Record discoveries fixed during delivery without filing them again. Evaluate remaining gaps separately.
2. How does the evidence change the value, order or approach of open work? Inspect the delivered project's live upstream issues, milestones, dependencies and maintained roadmap. Search even unlinked issues for shared assumptions. Check which approaches became viable or invalid, prerequisites changed, work became redundant, priorities shifted or successors became necessary.

In the #56 post-implementation review, group optional discoveries with matching review notes or existing issues. Keep a discovery advisory while its evidence supports only a preference or speculative improvement. Before writing, search for equivalents. On retry or resume reread issues, comments and relationships, including partially published changes. Update matching work once and add only missing links. For each uncovered gap that warrants follow-up, create one linked issue with origin issue, verified commit, run ID, sanitized evidence, impact, proposed outcome and testable criteria. Keep private evidence local.

Follow project conventions and operator authority. Explain and link authorized changes to scope, options, priority, milestones, dependencies and successors. Align the maintained local roadmap with confirmed changes. Preserve work pending approval, explicitly marking proposals such as retirement or closure. Offline or read-only, save proposals for retry and list unpublished items. Withhold readiness until live confirmation. If integration changes the implementation, repeat public checks and reassess affected conclusions against the integrated commit.

Report links to every created or updated issue, reasons for changes in priority and order, pending decisions and the next ready issue or why none qualifies. If nothing changed, say so and identify any remaining blockers. Recheck live issue state and blockers immediately before dispatch.

### 81 and 82 walkthrough

The [original `plan-roots-and-names` plan](https://github.com/dixson3/momotron/blob/d055d88622f1de897dc60b04f37201b2ed871278/.momotron/plans/plan-roots-and-names/plan.edn) and the report for run `20261227-01` document ten worker dispatches for configurable plan roots and sequenced names. A proposed grouping uses four dispatches. Keep every original acceptance criterion with its group.

| Issue and proposed dispatch | Original dispatches | Acceptance outcome and reason for the boundary |
| --- | --- | --- |
| #81 Resolve sources and reopen runs | `roots`, `storage`, `runtime` | The same configured-root and namesake fixtures show that discovery, state, stores and both controllers agree on which source and run they are using. This gives archive work a stable source and state layout. |
| #81 Publish and retain local records | `archives`, `ignores`, `rootproof` | Use those fixtures to show that a published record moves and verifies by explicit path, authored sources stay visible to Git and run state stays local. Portable records and Git visibility give this group its own acceptance outcome. |
| #82 Validate templates and reserve names | `template`, `allocation` | The matcher and counter share inputs when seeding the sequence. Test them together for continuity across `git init`, collision recovery and serialization across worktrees. This isolates allocation failures before wiring in the CLI callers. |
| #82 Create and reopen plans by the returned identifier | `creation`, `proof` | Exercise all three creation routes through the public CLI and verify the documented identifiers, lookup and reopening. This is the public acceptance outcome for the allocator. |

Finish #81 before #82. Allocation is scoped to the logical plan root, and the generated identifier must resolve to the correct state after an explicit reopen. Share a root/state/archive lifecycle fixture across the groups. Create and discover plans with a custom root, switch roots and reopen an explicit source path beside a namesake, then publish, copy and verify the record. Include historical `runs/` recovery and check Git visibility for authored plans and run records. Keep the #81 result as the baseline. At #82, exercise the changed creation routes and reuse the applicable lifecycle evidence. Repeat the affected lifecycle steps if identifier handling changes the path, state selection or archive references, or if new evidence changes the risk.

Ten historical dispatches would become four in this proposal. The run report records two invocations of the named 42-check CLI selftest, one under `archives` and one under `proof`, both including historical `runs/` recovery. The proposed count is one if the final inputs still exercise that behavior and no change or risk calls for another run. Use two if the earlier checkpoint needs its own evidence and later changes invalidate it. The reported suite totals of 156, 195 and 176 measure those runs individually and cannot establish an exact repetition count.

- **Block when an authored plan disappears from Git.** In a disposable Git project with the default plan root and naming disabled, run `momotron init`, `momotron graph new run` and `momotron graph new runs`. If `git check-ignore -- .momotron/plans/run/plan.edn .momotron/plans/runs/plan.edn` prints either path, the exclusion violates #81’s Git visibility requirement. Narrow the managed rule to the actual run directories under plan or state keys. Fix it in the current dispatch, then repeat the check for both authored plans and confirm that real run records remain ignored.
- **Escalate when fresh evidence changes a disposition.** If a later fixture reserves a sequence, removes that plan directory, then reproduces reuse of the reserved sequence after `git init`, record the commands, the two allocations and the impact on #82’s continuity requirement. Reopen the settled finding and carry over the validated pre-Git high-water mark under the shared lock. Retest the transition and the affected allocation checks in the current delivery. Record the evidence and impact before proposing a split if recovery requires a separate scope or owner.
- **Carry an initialization preference as a note.** If both reviewers accept and no blocker is open, a preference to run `git init` earlier in examples stays visible with the accepted revision. If the worker also discovers that an optional example could clarify where `git init` falls in the setup sequence, group it with the same note in the #56 post-implementation review. With the Git and pre-Git criteria already passing, the related discovery needs no plan revision, new work or additional review.

### Fictional importer walkthrough

At `abc1234` in run `demo-01`, the public importer accepts a file missing a required header. Keep [#40](https://example.org/importer/issues/40) open until the fix passes the missing-header test and a valid file still imports. Record the quoting defect and passing regression test in the delivery report. It needs no ticket. Library tests demonstrate built-in conversion, so post the test results on [#41](https://example.org/importer/issues/41) and propose retiring the redundant converter. Leave it open for operator approval.

A synthetic malformed third row reaches [consumer #43](https://example.org/importer/issues/43). The operator authorized reprioritizing open issues, changing milestones and adding dependencies. Add the reproduction to deferred [validation #42](https://example.org/importer/issues/42), raise it from normal to high and move it into the current milestone because consumers receive invalid data. Add one dependency making #43 wait for #42. Update the roadmap to put validation before consumption.

Search finds no diagnostics equivalent. File [#44](https://example.org/importer/issues/44) once and link it to [#40](https://example.org/importer/issues/40). Record “Importer #40, commit abc1234, run demo-01. A synthetic malformed third row produced no row number. Users cannot locate the error. Report the failing row safely. Verify that a malformed third row reports row 3 and that neither output nor logs expose input values.”

After confirming the fixes and live tracker state, report “[#40](https://example.org/importer/issues/40) passed header and quoting retests. [#41](https://example.org/importer/issues/41) remains open pending retirement approval because conversion is built in. Invalid rows raised [#42](https://example.org/importer/issues/42) to high priority this milestone, ahead of [#43](https://example.org/importer/issues/43), which now depends on it. The roadmap reflects that order. Filed [#44](https://example.org/importer/issues/44) for safe row diagnostics. Live checks confirm #42 is unblocked and ready next.”

## Deliver the milestone

Transfer the exact revision or digest, review record, commands, environment, results, exclusions, unresolved owners and next verification to the issue or handoff. A fresh session checks the same identity and evidence before repeating a step. Preserve the project's approval boundaries.

Independently exercise the changed behavior through its public entry points. Complete the post-implementation review above before claiming completion or selecting any next milestone. Publish with `--refuse-drift`, verify the reported `run_dir` by explicit path and record the commit and run ID before starting a dependent milestone. Follow the project's authorized PR or direct-push workflow for the delivery changes. Keep new run data local and outside Git staging, commits and upload. For direct integration, test the merge against the fetched target in a separate detached worktree. If the target advances, integrate and verify again. Confirm the remote commit and issue state before cleanup. For verified delivery check accepted bytes, HEAD and the remote ref on initial publication and interrupted retries, including after a terminal record. Ordinary interrupted publication after that point uses stored drift. A completed publish verifies the archive and reuses recorded drift and delivery. Independently check current HEAD, bytes and remote ref.

### Retain a published run before worktree cleanup

Use the reported state base for custom roots and retain historical `runs/` paths. Before removing a delivery worktree, use the reported `run_dir` and retain its whole verified record. For a new default-root plan use the primary project's ignored `.momotron/plans/<plan>/run/<run-id>/`. Check `git check-ignore --no-index` and empty `git ls-files` for the destination before and after copying. Create an exclusive destination, preserve every source file and historical reference, compare contents and run `graph verify` on the destination by explicit path. Keep the worktree if the destination exists or any check fails. Once retention is verified, remove the delivery's clean worktrees and merged branch. Record the verified destination and run ID in the handoff.


### Delivery checkout checks

Run `scripts/execute PLAN WORKSPACE` with the delivery link or an existing directory inside it. The helper runs Momotron’s `graph worktree-check --workspace DIR` before looking up Sol. It uses the canonical root for execution and the private Git directory for the per-plan model pin. `graph execute --require-linked-worktree` rechecks after selection and binds the run to the checkout and branch. Subsequent launches enforce the binding automatically.

If refused, inspect the original project and run ID, compare its local `controller.json` root and ref with `git worktree list --porcelain`, and restore the original checkout and branch. Keep the live store available for resume. The archived receipt contains fingerprints for offline verification. Momorun owns branch naming, push and PR decisions, retention and cleanup.
