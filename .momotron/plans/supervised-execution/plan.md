# Reliable supervised agent execution

Status: **approved for implementation by James Dixson; execution delegated through acpx. Live-trial and adoption gates remain pending**.

Three Momotron review runs were completed: the first requested workflow/authority corrections, the second requested evidence-accounting corrections, and the third returned [pass](reviews/red-team-review-3-1.md). Mechanical conformance and portability passed. The final reviewer verified 26 distinct synthetic checker cases. Final candidate digest: `c44fc3203fb9bff5d77b96eecb5a4c2c58bd56bb9752bf918be4a40bb6337e70`.

This plan first fixes the acceptance failures in configurable planning, then adds the observability and session controls needed to evaluate whether persistent agent groups improve execution. The authoritative executable definition is [plan.yaml](plan.yaml); detailed requirements are in [the execution contract](plan-assets/execution-contract.md).

## Work sequence

| Group | Deliverables | Acceptance boundary |
| --- | --- | --- |
| 1. Restore safety | Publication/claim exclusion, bound-review cancellation, crash-boundary recovery, planning bindings, literal requests, consistent staged-write instructions, collision-safe acpx IDs and acknowledged models | Fresh independent remediation review and regression tests |
| 2. Make progress observable | Durable progress API, verified milestones, bounded event views, deterministic foreground supervisor, leases and fenced actions | Behavioral tests for stale/forged events, owner failure, competing supervisors and ambiguous effects |
| 3. Bound agent context | Optional per-group/per-role session reuse, verified successor checkpoints and separate advisory controller | Fresh-attempt defaults preserved; reviewer isolation, rotation, relocation and stale-proposal tests |
| 4. Certify integration | Status/CLI, SPEC/architecture/schema/skill updates, packaging, deterministic trial harness and independent final acceptance | Full suite, lint, supported Python/install checks and no unresolved medium/high findings |
| 5. Compare live behavior | Human-authorized planning smoke plus three-policy comparison on disposable fixtures | Honest PASS/FAIL/INCONCLUSIVE evidence followed by a separate human adoption decision |

There are **11 bounded tasks and two product-phase human gates**, with the live gates inside an explicit outcome-bearing process: rejecting authorization skips live evaluation and rollout. Every task has commands that can fail, a finite retry budget and explicit dependency ordering. Independent acceptance has one attempt; failure stops for a human-approved repair successor instead of repeatedly retrying a read-only reviewer. Newly named test files are implementation deliverables, not tests claimed to exist already.

## Design choices to review

- Use one persistent session for a bounded group **and role**, not one unbounded project conversation. Keep independent reviewers fresh. Preserve per-attempt identities and checks.
- Keep the deterministic runner authoritative. A separate acpx controller proposes actions through a validated interface; it cannot approve work, extend budgets or retry unknown effects.
- Distinguish process liveness, worker assertions and verified milestones. Repeated heartbeats do not establish progress.
- Keep existing fresh-per-attempt behavior as the default. Reuse, rotation and controller automation are opt-in until measured.
- Track actual session loads/reconnects/compactions and usage. The earlier implementation already used one persistent session with no recorded Pi compaction; repetition is not proof of a restart.
- Do not enable policies globally or push/publish as part of this plan.

## Live trial boundaries

The live trial requires its own human authorization after independent implementation acceptance. Proposed ceilings are **24 model prompts total and 45 minutes**, including planning smoke, workers, controller and retries, with **10 minutes active time per attempt**; lower operator limits prevail. Budgets and pre-dispatch reservations persist across restarts. Operator wait consumes the total deadline but not a suspended attempt's active-time allowance. The operator selects provider/model and supplies any monetary ceiling. Missing budget observability blocks launch; a breach must remain reportable as truthful failed evidence.

Compare fresh-per-attempt, persistent-group and bounded-group on two matched multi-node disposable fixtures. Record order/cache confounds, verified-milestone latency, context reconstruction, usage availability, interventions and correctness. Remaining budget may be insufficient; report INCONCLUSIVE rather than fabricate coverage. An inconclusive trial is not evidence to change defaults.

## Review and authority

The operator approved implementation with “execute the plan using acpx.” Mechanical conformance, independent red-team and portability checks passed before the designated approval gate was resolved. Live-trial and adoption decisions still require separate operator approval. Review results are stored under [reviews/](reviews/); original direction and evidence are under [references/](references/).

After final plan approval, use the current-session adapter and the existing runner to implement the plan; do not depend on the new supervisor to build itself. Source is currently untracked in this checkout, so a plain isolated worktree would omit it. Bind the source checkout explicitly and keep destructive tests confined to temporary fixtures.
