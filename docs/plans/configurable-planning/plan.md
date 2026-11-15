# Configurable planning lifecycle

Status: authorized for implementation; prepared for a fresh Pi/Opus 5.5 session.

## Objective and authority

Make planning itself a configurable, overridable and composable process, rather than a sequence encoded in SKILL.md. The operator approved implementation and explicitly requested updates to SPEC.md and docs/architecture.md. Implement and validate the entire change. Do not invoke yf-* skills or beads: those protocols are disabled for this project by the operator. Use uv for Python. Do not push, publish, or commit application changes without additional authorization. Commit changes to this plan and its execution log as bookkeeping only.

The checkout initially has no commits and all application files are untracked; preserve them. A worktree would not contain these sources. Work in this checkout, with one implementation session owning edits.

## Evidence and current constraints

SKILL.md owns scope, investigation, drafting, freeze/validation, and applying revisions. The built-in planning-review process already owns mechanical conformance, red-team, verdict, revision-request recording, portability and approval. Its reviser must not edit the candidate; the root reviser does edit it afterward. Root reviewer prompts overlap process-local prompts.

Runtime modules are under skills/momotron/scripts/momotron_lib/. graph.py constructs review/product graphs; runner.py selects only those phases and permits only review before approval. Review attempts bind to the current candidate digest; candidate edits supersede review. Product claim locks the definition. bundle.py freezes process closures and refuses definition changes after product starts. Processes are acyclic; retry repeats a single node. Config entries replace by ID; no inheritance/graph-patch feature exists. Wrappers need distinct base IDs to avoid recursive references. Approval currently recognizes any executed approve gate in a completed review; scope approvals must never trigger product authorization.

## Architectural decisions

Introduce a planning phase using the existing runner, adapters, typed packets/results, durable attempts and recovery. Keep its frozen workflow identity distinct from candidate plan revisions. Planning completion must never itself authorize product execution.

Bootstrap must accept objective/context before a complete executable plan exists. Freeze the selected planning workflow closure independently of the candidate product closure. Changing shared configuration must not alter an in-flight planning workflow. Preserve portability and digest verification after relocation.

Draft/revise nodes produce staged candidate content. Publish through a runner-owned validated operation with a base-revision/digest check, durable provenance and crash-safe reconciliation. A stale result cannot replace a newer candidate. Do not weaken review digest checks or product immutability to permit drafting. Define the exact files that form each digest and how staged artifacts are excluded. Retain reproducible candidate/review history without requiring a database.

Invoke candidate review through a lifecycle-aware operation with explicit approved/revision-requested/rejected outcomes. Bind each review to a published candidate and frozen review closure. Explicitly designate final candidate approval; other human gates cannot grant product approval. Preserve operator authority to start review and extend review budgets: support recorded operator authorization at planning start or an explicit durable human pause, rather than fabricating an actor.

Represent bounded revise/review repetition as explicit durable lifecycle rounds, keeping ordinary process graphs acyclic. Enforce budget across resume/restart; rejection is not an automatic request to revise. Define cancellation and failure propagation.

Human questions during scope must be durable, resumable and included in dependent context packets. Agent-produced answers cannot resolve human gates. Research/investigation must be usable before product approval as part of planning, with appropriate outputs and working-directory bindings.

Use composition for extension: reusable named subprocesses and distinct base/wrapper IDs, typed inputs/outputs, whole-process replacement through existing precedence. Do not add graph patching, arbitrary cycles, parallel execution, a database, or Herdr support in this change. A project must be able to insert an assessment or replace a drafting component without editing the installed skill.

## Implementation sequence

### 1. Contracts and compatibility

Read SPEC.md, architecture, schemas and relevant implementation/tests completely. Update SPEC.md and docs/architecture.md to describe the selected concrete design, including planning run identity, candidate publication, review rounds, designated approval and compatibility. Extend configuration and exported schemas with planning selection and necessary lifecycle contracts. Keep code validation and exported schemas aligned. Define old-bundle compatibility and explicit migration/version behavior; never silently reinterpret historical approvals.

### 2. Bootstrap and candidate lifecycle

Add planning-start CLI behavior and durable planning state. Freeze workflow closure and input context before dispatch. Implement staging/publication, candidate revision provenance, concurrency guards and recovery for interrupted publication. Integrate with freeze/validation without invalidating planning attempts for legitimate candidate edits. Preserve existing manual new/freeze/review/approve workflows.

### 3. Runner and review integration

Add planning eligibility, graph selection, packets, dispatch and result validation using existing adapters. Make work-ready/blocked-human/in-progress/completed semantics consistent across phases. Add durable human answers and review handoff/return. Implement finite revision rounds and explicit final approval designation, with phase-scoped authorization and preserved product locking. Prevent overlapping planning/product mutations and stale child review results.

### 4. Built-in process and skill refactor

Ship default planning process and reusable components covering request capture, scope, investigation, draft, candidate validation, review and revision. Move lifecycle-specific prompts into owning bundles; retain generic worker/controller roles and remove or explicitly consolidate duplicate reviewer prompts. Make SKILL.md a thin start/resume/dispatch/submit/human-handoff guide without hard-coded sequencing. Provide a project override and composed wrapper example, including pre-draft research or an extra assessment. Ensure packaging includes all new assets.

### 5. Visibility and documentation

Update status/next/resume/render views to expose planning phase, candidate revision, review outcome, remaining rounds and human waits. Diagrams must represent the implemented lifecycle truthfully without depicting unsupported graph cycles. Update README.md, docs/okf-profile.md, docs/requirements-matrix.md and relevant handoff/validation docs alongside SPEC.md and docs/architecture.md. Explain override precedence, base IDs, input/output contracts, approval authority and migration. Mark uncertified adapter behavior accurately.

### 6. Certification and review

Run baseline tests before edits, recording any pre-existing failures. Add behavioral tests for the criteria below. Run uv run pytest and uv run ruff check . plus the repository's existing relevant package/install/relocation checks. Inspect the final implementation for spec/architecture agreement. Record exact commands/results and limitations in log.md. Do not weaken tests to fit an incomplete implementation. Finish with changed areas, validation evidence and any remaining limitations.

## Acceptance criteria

| Area | Required evidence |
| --- | --- |
| Bootstrap | Objective-only start reaches a planning node without a complete product plan or product approval. |
| Configurability | A project override changes actual execution order; composed base/wrapper IDs resolve and freeze correctly. |
| Isolation | Planning workflow digest stays stable through candidate revision; catalog edits do not change the running workflow. |
| Publication | Invalid/stale/competing candidate submissions cannot replace a valid current candidate; interrupted publication recovers consistently. |
| Review | Every review binds a candidate; revision creates a fresh review; stale review cannot approve a newer revision. |
| Authority | Scope approval, planning completion, workers and controllers cannot authorize product execution; only designated human candidate approval can. |
| Bounds | Revision limits survive resume; extension requires a human; rejection and revision requests have distinct behavior. |
| Human input | Pending questions survive restart, answers are recorded and reach dependent nodes, agents cannot impersonate answers. |
| Research | A planning research subprocess informs the draft before product approval. |
| Product safety | First product claim locks definition; changes still require successor; existing manual flow works. |
| Durability | Interrupt/resume, concurrent claims, candidate publication and relocated bundles preserve identities and recover conservatively. |
| Distribution | Installed skill and wheel include new process assets and run without the source checkout. |
| Documentation | SPEC, architecture, schemas, skill and examples agree with tested behavior; compatibility is explicit. |

## Handoff

Implementation session: acpx Pi session `momotron-configurable-planning`.
Requested model: Opus 5.5; accepted ACP model ID `magpie/claude/claude-opus-5-5`.
The implementation session should make concrete internal design decisions within these requirements, document them, implement all stages, and run validation without asking for repeated approval. Stop only for a material blocker or an outward action outside the authorization above.
