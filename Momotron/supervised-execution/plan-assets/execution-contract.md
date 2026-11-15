# Execution contract

## Objective and boundaries

Correct the six confirmed acceptance findings and resolve publication crash-boundary durability. Then add structured progress, deterministic supervision, bounded group/role session reuse, and an optional persistent acpx advisory controller. Do not treat session persistence as a proven cure for repetition. The observed implementation already used one persistent session, with one recorded prompt/load, no Pi compactions and reported per-response totals growing from about 47k to 412k tokens.

Implementation is authorized only after the plan's designated human approval. This drafting/review session is not implementation authorization. No pushing, publishing, external communications or deletion of unrelated work is included. Application changes remain uncommitted unless separately authorized; commit plan bookkeeping with explicit paths. Do not invoke yf-* skills or initialize beads. Use uv-managed Python.

Use the existing runner, current-session adapter and manual review path to implement this plan; do not require the new supervisor/session policy to orchestrate its own creation. Execute one task at a time against logical binding `repo`. Keep the plan bundle outside destructive test fixtures. The source checkout currently contains untracked application files: a bare git worktree would omit them. Tests must use temporary fixture repositories or explicit safe source copies. No git clean/reset or broad staging.

## Shared engineering requirements

Each task produces a concise checkpoint under its packet's artifact_dir: changes, decisions, commands with actual exit codes, unresolved issues and next action. This is interim reporting until the progress API exists. Record no credentials, full environment dumps or unredacted provider payloads. Never claim tests passed merely because stdout contains a success string.

All newly named test files in plan checks are deliverables, not existing evidence. Populate them with behavioral scenarios below; passing stub tests is not acceptance. Preserve existing coverage and add regressions that fail on the reviewed baseline. Full-suite failures block certification. Review uses a fresh agent with no author-session history, consuming the bundle and referenced changes.

Update SPEC.md, docs/architecture.md, exported schemas, code validation, README, SKILL.md, examples, requirements matrix and validation documentation as behavior changes. Retain old manual flow, existing bundles, schema-version policy and default fresh-attempt behavior unless a documented migration is necessary. New session reuse/controller automation is opt-in. Do not reinterpret historical approvals or receipts.

## 1. Runtime safety and publication

Reproduce R1/R2 from references/acceptance-reproductions.md before fixing. Establish one documented lock order and transaction policy across publish, approval, product claim, cancellation, adoption and recovery. A prepared publication must exclude incompatible transitions before files change. Do not merely detect digest mismatch afterward. Test deterministic interleavings and real separate processes with bounded timeouts/barriers; kill hung children and retain diagnostic evidence.

Cancel a planning lifecycle atomically invalidates its bound review and outstanding results/gates; it must not implicitly cancel an unrelated standalone review. Explicit later review is a new authorized action. Verify stale results and stale controller proposals cannot revive the cancelled lifecycle.

Make publication snapshots and replacement durable: file/directory fsync, staged/backup digest verification, intermediate rename recovery, and idempotent finalization. Inject interruption before/after each relevant rename and intent/finalization boundary. Check partial old/new member mixtures, disk damage, cleanup, and existing lock semantics. Crash uncertainty must block for human reconciliation rather than silently overwrite or auto-retry effects. Process-kill tests do not certify real power-loss behavior; state the residual limitation accurately.

## 2. Bootstrap and worker instructions

Define planning bindings before candidate drafting, independent of product bindings, with explicit precedence/collision rules and portable logical names. Preserve them across candidate publication, resume and relocation; validate supplied directories. Test objective-only start with a repository-bound investigator through draft publication.

Make literal request text unambiguous from request-file input. Preserve long Unicode/newline requests verbatim; existing-file-looking literals remain literal. Define compatibility for old request-file behavior explicitly; errors remain JSON envelopes.

Render consistent packet, role and outer adapter permissions. Explicitly allow candidate_dir and the packet's result/artifact destinations while protecting live plan/closure/ledger and other attempts. Test both planning and product permissions, current/command/acpx packets and staged revision; no broad execution-directory write permission.

## 3. Adapter identity and model controls

Use collision-resistant session keys containing stable bundle, group/role and generation identities; preserve exact ACP/native IDs and launch receipts. Test same working directory across two bundles and IDs that sanitize identically. Cancellation/status must target the intended session. Validate model/config selection against advertised adapter capabilities and record acknowledgement; reject unknown selectors without silently using defaults. No credentials in receipts.

Document lifecycle identity distinctions (bundle/run/node/attempt, group, session generation, acpx record, ACP session, native session). Configuration provenance and effective policy must be inspectable. Keep portability: missing native session on another machine resumes through an explicit checkpoint/successor policy, not a fabricated same-session claim.

## 4. Structured progress

Add runner-owned emit/show APIs with ordered persisted events: heartbeat, milestone, check-result, question, blocker and checkpoint. Bind to active attempt, packet/workflow identity and expected revision or sequence; define duplicate, stale, concurrent and reordered emission behavior. Workers never write the ledger directly. Events must not change definition digests or grant completion/approval.

Separate observed liveness, worker assertions and runner-verified milestones. Only check evidence/artifact validation advances verified-milestone time. Test forged claimed passes, duplicate events, late cancelled attempts, noisy heartbeats without progress, malformed payloads and payload limits. Use allowlisted/redacted payload fields, bounded storage/retention and crash-safe checkpoint projection. Retain authoritative audit links when compacting event views. Transcript excerpts are optional diagnostics, never authoritative progress.

## 5. Deterministic supervisor

Provide an explicit foreground supervision loop with stop/resume; no implicit daemon installation or cron. It consumes durable progress and ACP lifecycle signals and reports healthy/quiet/stalled/blocked/unknown distinctly. Process liveness alone is not productive progress. Use a testable clock and configurable budgets; unknown telemetry cannot be treated as proof of a stall. Define behavior on owner death, transport disconnect, clock jumps and provider delays.

Initial default is observe/report. Actions carry IDs and expected ledger revision; one owner lease/fencing token prevents competing supervisors from applying stale decisions. Support checkpoint requests only through an advertised mechanism; a queued prompt is not an interrupt. Cancel/restart requires explicit policy and existing recovery authority, never an automatic retry of ambiguous effects. Verify no duplicate dispatch after crashes or two supervisors.

## 6. Bounded group sessions

Introduce explicit optional session_group and role/policy settings, versioned and frozen with the workflow. Serialize dispatch within a session. Each node retains its own packet/results/checks; stale output never completes another attempt. Independent reviews always use a separate fresh session. Previous conversation is a cache; packet plus accepted artifacts remain sufficient to resume.

Policies: fresh-per-attempt (compatible default), persistent-group (comparison option), bounded-group (opt-in). Rotate only at safe task boundaries or after explicit reconciliation, using a verified handoff with candidate/workflow digests, accepted decisions, artifact references, checks, unresolved issues and next action. Record predecessor/generation. Thresholds are configurable; no universal token limit or repetition phrase is assumed correct. Unknown usage remains unknown. Test context growth, role change, changed candidate, lost session, unavailable model, ambiguous dispatch and relocation.

## 7. Advisory controller

Keep the existing post-result decision path compatible. Add a separately configured, persistent acpx controller consuming compact event/checkpoint packets. Give it no direct worker-edit or ledger-write authority. Use an explicit proposal schema: wait, request-checkpoint, ask-human, cancel, rotate; the runner validates current revision, lease, attempt identity, budget and allowed action. Completion/approval/recovery authority is unchanged. A controller cannot grant its own permissions or extend budgets.

Keep a deterministic rules-only fallback; controller outage/malformed output cannot become approval or cancellation. Record proposal, validation and resulting effect separately and idempotently. Bound event window, output size, call count and controller timeout. Test stale proposals, forged evidence, repeated proposal IDs, conflicting controllers, controller restart and a prompt attempting to override runner policy. Do not feed full worker transcripts into the controller by default.

## 8. Integration, independent acceptance and live trial

Integrate progress/session/supervisor views into status and CLI, with explicit source/age of evidence. Document capability gaps. Add fake-adapter end-to-end tests covering all policies, progress, controller restart and safe rotation. Run full pytest, Ruff, YAML checks, package/installed-copy tests and supported Python versions. Review frozen runner assets separately from the changing implementation; use the approved bundle as the execution definition.

The `authorize-live` product gate must remain blocked until the operator supplies the effective model/provider, maximum prompt count and wall-clock budget, confirms credential availability without revealing values, and approves disposable fixture execution. Proposed ceiling: 24 model prompts total including controller calls and retries, 45 minutes total, at most 10 minutes per worker attempt. Budget accounting must count reconnect/retry prompts and stop safely on exhaustion; if adapter cannot enforce/observe the budget, do not launch. No unattended extension. Any monetary ceiling the operator supplies is binding; if cost is unavailable, stop for an alternative bound rather than claiming compliance.

After authorization, first run a real planning smoke flow with explicit model acknowledgement through scope, draft and review. Human scope/review decisions must be made by the operator; the trial cannot impersonate them. Stop at final approval; no product effects are needed. Then compare fresh-per-attempt, persistent-group and bounded-group using two matched disposable fixtures with at least two implementation nodes each. Reset fixtures by recreating directories from immutable fixture input, not user checkout resets. Same model/provider, tools, objective and checks across arms; vary/order-record arms, distinguish warm caches, and report sample limitations. Use remaining budget after smoke; insufficient budget means INCONCLUSIVE, not an invented result.

Record actual loads/reconnects/compactions, usage availability, time to verified milestones, repeated-read/context reconstruction samples, controller interventions, acceptance failures and orchestration overhead. Do not infer lifecycle from model phrases. Live quality/performance findings may be PASS/FAIL/INCONCLUSIVE with evidence; an inconclusive result does not justify enabling reuse by default.

Final certification includes an independent review artifact and a trial evidence manifest. Human rollout gate decides adoption based on those artifacts; no policy is enabled globally automatically. Fixes discovered outside this approved definition require an explicit successor/amendment flow, not edits to an executing plan.
