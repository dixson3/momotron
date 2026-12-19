---
name: momorun
description: Deliver an issue or a sequence of milestones in isolated Git worktrees with Astra planning and independent reviews, Sol implementation, and progress reports to the overseeing session. Use when the operator requests this delivery workflow.
compatibility: Requires the Momotron skill and its compatible PIM binding, Git, Bash, uv, pi, acpx, and access to the selected models.
---

# Momorun

Use the installed `momotron` skill for the plan lifecycle, packet contracts, operator gates, recovery and archive verification. Resolve the helpers below relative to this `SKILL.md`. They use the sibling `momotron/scripts/momotron.py`; set `MOMOTRON_CLI` to its absolute path for a different install layout.

## Assign the work

- Start each delivery on a named branch in a linked worktree based on the fetched target. Give every agent the absolute worktree path. Resume an existing delivery in its original worktree so its live run store is available.
- Plan one milestone at a time with `magpie/codex/gpt-6.2-astra`. Check model availability before assigning work. Pin prerequisite milestones by commit and run ID. For a design decision, put the proposed answer and supporting source evidence in the plan for review.
- Give the review and red-team packets to separate, fresh Astra sessions. In pi, set `model` explicitly and leave `inherit_context` off. Give each reviewer its own packet and pinned revision; keep the other verdict private until both are submitted. Record the reviewing model in each result summary.
- Once Momotron reports the revision validated, launch from the delivery worktree with `"$MOMORUN_DIR/scripts/execute" PLAN "$PWD"`, where `MOMORUN_DIR` is this skill's directory. The launcher selects pi and `magpie/codex/gpt-6.2-sol` for controller and worker. Its transport records the prompt exit status and discards raw prompt output, including stderr. Structured results and acknowledgements remain available in the run.

## Report to the overseeing session

The session that accepted the delivery owns progress reporting. When periodic monitoring is requested, use the requested cadence, defaulting to five minutes. In pi, schedule one read-only, one-shot agent from that session. Before a run exists, report a concrete planning or review checkpoint. During execution, have the agent call:

```sh
"$MOMORUN_DIR/scripts/progress" WORKTREE PLAN RUN_ID
```

The helper passes through `graph observe --compact --expect-run RUN_ID` JSON. Both normal progress and blocked-human observations exit successfully. Superseded runs exit 13 with expected and actual run IDs, and observation errors retain their CLI status.

Relay the current owner, closed-task count, controller health and pending decisions. Keep the run ID and timer ID with the delivery so a resumed session can find the existing timer. Rearm after each report while work continues. Stop at completion, cancellation or an operator gate. Discard late reports from superseded runs. If the host cannot schedule a session notification, tell the operator which updates it can deliver.

## Deliver the milestone

Independently exercise the changed behavior through its public entry points. Publish with `--refuse-drift`, verify the archive and record the commit and run ID before starting a dependent milestone. Follow the project's authorized PR or direct-push workflow. For direct integration, test the merge against the fetched target in a separate detached worktree. If the target advances, integrate and verify again. Confirm the remote commit and issue state, then remove this delivery's clean worktrees and merged branch.
