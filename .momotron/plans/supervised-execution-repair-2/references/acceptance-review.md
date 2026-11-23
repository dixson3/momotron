# Acceptance review and orchestration recommendations

Status: **acceptance blocked; corrections required before live acceptance**. Six confirmed findings are recorded below. Review completed with no application edits.

## Verdict

The implementation provides the intended configurable planning structure and passes the existing 236-test suite, but two independently reproduced runtime defects violate publication immutability and cancellation isolation. Additional bootstrap, prompt and adapter identity defects undermine live use. Automated suite success therefore does not constitute acceptance.

| Criterion | Review result |
| --- | --- |
| Publication / product immutability | Fail: a prepared publication can overwrite a newly locked product definition. |
| Cancellation / phase isolation | Fail: cancelling planning leaves its bound review active and able to approve. |
| Objective-only planning / investigation | Partial: bootstrap works; pre-draft target bindings fail and long literal requests crash. |
| Configurability / composition | Implemented and covered by focused tests; no new blocker found in catalog override/composition. |
| Worker instructions / live adapters | Fail for instruction consistency; live behavior remains uncertified. |
| Approval designation / revision budgets | Focused tests and source support intended ordinary behavior; concurrent publication and cancellation exceptions remain. |
| Compatibility / relocation / packaging | Existing tests support manual flow, schema-1 approval preservation, relocation and installed bootstrap; not every historical in-flight shape is certified. |
| Crash durability | Partial: between-member recovery is tested; rename-boundary/power-loss behavior remains unverified. |
| Spec and architecture | Updated to describe the feature, but implementation does not yet satisfy all stated guarantees. |

## Runtime acceptance blockers

### R1. Publication can overwrite a product definition after it is locked

Priority: high; acceptance areas Publication, Product safety and Durability.

`planning.py:639` checks approval/locking during preparation, but releases the ledger lock before file replacement at `planning.py:711`. Review/approval/product-claim operations do not share the publication exclusion or refuse the pending publication (`runner.py:610`, `runner.py:731`). A second caller can approve the old candidate and claim product work in that gap. Publication then replaces the files before finalization raises `definition-changed`.

Both runtime reviewer and parent reproduced this using a deterministic API interleaving at `_apply` in a temporary bundle. Parent output:

```text
publication error: definition-changed
locked digest matches disk: False
publication pending: True
```

This reproduces the concurrent-operation ordering without relying on timing; it is not a full multi-process stress test. The failure occurs after the locked definition has already been overwritten. Correction: coordinate all definition-sensitive transitions with publication, reject incompatible operations while intent is pending, and preserve exclusion through recovery. Add an interleaving regression and a simultaneous-process test.

### R2. Cancelling planning leaves its bound review active

Priority: high; acceptance areas cancellation, authority and phase isolation.

`planning.py:958` cancels/abandons the planning run but does not cancel the bound child review. `runner.py:111` can still select that review, and its designated approval gate can create product execution (`runner.py:919`). Both reviewer and parent reproduced:

```text
child after cancel: active
approved after cancel: True
planning status: cancelled
```

Correction: cancellation must terminate the bound review and invalidate its outstanding results/gate capability. A later explicit standalone review may be allowed, but must be a new lifecycle action. Extend the cancellation test beyond a planning worker to a running bound review and reject stale completion/approval.

### Additional durability gap, not a reproduced crash

Source inspection found unsynced backup copies and a two-rename directory replacement (`planning.py:476`, `planning.py:502`). Recovery checks visible old/new members but does not account for `.pubold`/`.pubtmp` intermediates (`planning.py:571`). A crash between renames and power-loss durability remain unverified; existing injection tests interrupt between members. Add boundary-specific fault injection and verify directory/file fsync guarantees. Do not claim a reproduced data-loss outcome from this source-level concern.


## Scope and evidence

Read-only review against plan.md, SPEC.md, the implementation and process-observations.md. No application changes or live adapter trial were made during this review. Temporary CLI probes ran outside the repository. Runtime source references below are relative to `skills/momotron/scripts/momotron_lib/`. Runnable probes are saved in [acceptance-reproductions.md](acceptance-reproductions.md). The parent previously verified the final formatted tree with 236 passing tests and clean Ruff; that result is evidence of suite health, not proof of every acceptance criterion.

## Confirmed integration findings

### A1. Planning cannot bind an investigation checkout before drafting

Priority: high; acceptance area Research/Bootstrap.

`skills/momotron/scripts/momotron_lib/bundle.py:575` accepts binding names only from candidate `plan.yaml.bindings`, initialized empty by objective-only bootstrap (`bundle.py:314`). A project override of planning-investigate using `executor.cwd: repo` cannot be supplied `--bind repo=/checkout`: the CLI rejects `binding-unknown`. Without the binding it later fails at `runner.py:386`. The reviewer reproduced this with an overridden investigator in a temporary project. The parent independently reproduced objective-only `plan start` succeeding followed by `run demo --bind repo=<temporary checkout>` failing with exit 2 and `binding-unknown`, and inspected the binding implementation.

Required correction: declare and resolve planning bindings independently of the as-yet-unwritten product plan, include them in packets and preserve logical names across relocation. Add an objective-only CLI regression with a bound pre-draft investigator.

### A2. Long verbatim requests crash plan start

Priority: medium; acceptance area Bootstrap and CLI error contract.

`verbs_plan.py:104` calls `Path(req).is_file()` on arbitrary literal request text. A paragraph longer than the platform filename limit raises an uncaught OSError rather than returning a JSON envelope. Both reviewer and parent reproduced exit 1 with `Errno 63: File name too long`, passing eight repetitions of “Please investigate the configuration and propose a durable implementation. ” through `--request`.

Required correction: separate literal `--request` and `--request-file`, or safely treat path-probe errors as literal text. Test long text and a literal that happens to name an existing file so intent is explicit.

### A3. Worker permissions contradict staged drafting

Priority: high for live agent acceptance; acceptance area built-in process/adapter integration.

`runner.py:405` prohibits editing `execution/` and `plan.yaml`, then directs a staged worker to edit `candidate_dir/plan.yaml`; candidate_dir is inside `execution/attempts/`. `adapters_ext.py:28` repeats the prohibition in the outer acpx prompt. The process drafter prompt requires those edits. Parent inspected both conflicting instruction sources.

Required correction: explicitly permit only the supplied candidate subtree and result/artifact destinations while protecting the live definition, ledger and other attempts. Test generated packets and adapter prompts, then perform a live draft/revise trial. Existing test callbacks write candidates directly and never obey these prompts; installed/wheel tests reach capture, not live drafting.

### A4. acpx session names are not collision-safe

Priority: medium; adapter integration risk, predating the planning addition.

`adapters_ext.py:142` derives names only from a sanitized attempt ID. It omits bundle identity; two bundles sharing a target cwd and node ID resolve to the same acpx named-session scope. Sanitizing also collapses distinct graph IDs: the parent verified `product:work/step#1` and `product:work-step#1` both produce `momo-product-work-step-1`. Dispatch uses `sessions new` and cancellation routes by that name. The exact effects under concurrent live dispatch were not tested, but identity collision is confirmed.

Required correction before grouped-session rollout: derive names from stable bundle identity plus role/group and a collision-resistant suffix; retain actual ACP/native session IDs in receipts. Test concurrent distinct bundles in one checkout and distinct names that sanitize identically.

## Findings about the observed implementation session

The implementation already used one persistent acpx Pi session. Parent verification found one initialize, one session/load and one session/prompt in the retained ACP journal. The Pi transcript contains one user message, 177 assistant messages, 200 tool results and zero compaction entries. A connection closed only after completion. Repeated “pasted transcript” language did not coincide with a recorded restart or compaction.

Reported per-response totalTokens increased from 46,873 to 412,176; the last response reported 410,576 cache-read tokens. These are provider-reported usage figures, not independently measured context or actual charges. They establish substantial accumulated history in the reported usage. They do not identify why the model repeatedly reoriented. Provider-side context transformation and model behavior remain unproven hypotheses.

Therefore, reuse alone is not a remedy. Persistent sessions can reduce repeated setup while accumulating enough history to increase reconstruction cost and distraction. Lifecycle telemetry must distinguish actual load/reconnect/compaction from language generated by the model.

## Recommended session policy

Use bounded persistence by **bundle + epic/group + role**, not one session for the entire project and not necessarily a fresh session for every implementation node.

| Role/work | Recommended default |
| --- | --- |
| Related implementation nodes in one group | Reuse a persistent session serially while context remains useful and bounded. |
| Red-team and independent acceptance reviewer | Fresh isolated session; consume approved artifacts, not the author's conversation. |
| Controller/supervisor | Separate persistent session consuming compact structured events and verified checkpoints. |
| New phase, materially changed candidate, or excessive/stagnant context | Create a successor session from a verified handoff, preserving provenance. |
| Retry after ambiguous external effects | Reconcile effects first; neither reuse nor a new session makes retry safe. |

Each node still has a distinct attempt ID, packet digest, result path and acceptance check. Session reuse must not reuse results or allow an older node's output to complete a newer attempt. The packet and accepted artifacts remain authoritative; prior conversation is a cache of context, not an undeclared dependency. Replace the adapter's absolute “use nothing from prior conversation” rule with this explicit contract when reuse is implemented.

Freeze the policy with the workflow and record effective agent, full model ID, provider and configuration provenance. Current `schema.py:360` allows acpx agent/timeout/permission but no model or session policy; parent confirmed `acpx.model` is rejected as an unknown key. Add explicit model/config selection and verify adapter acknowledgement rather than assuming a global default.

Define a stable `session_group` (or equivalent) in the process contract rather than deriving an epic from task titles. Nodes sharing a session must dispatch serially; separate groups may use separate sessions if concurrency is supported later. A session identity should include bundle ID, group ID, role and a generation number, with actual ACP/native IDs retained in the receipt. Rotation increments the generation and records the predecessor and checkpoint digest. A resumed session must not receive a second in-flight attempt until the first has a known outcome.

A checkpoint should contain the current node and candidate/workflow digests, accepted decisions, changed-file references, checks already run with results, unresolved issues and one concrete next action. Verify referenced artifacts before handing it to a successor. This is bounded context restoration, not wholesale transcript replay.

Do not pick a universal context threshold yet. Benchmark fresh-per-attempt, unbounded persistent and bounded persistent groups on comparable work. Candidate rotation signals include context growth, repeated reads of unchanged material, time since a verified milestone, repeated settled decisions and tool output dominating context. Language such as “previous session” is a diagnostic hint, not sufficient reason to cancel work.

## Incremental progress and supervision

Today the acpx adapter writes an intent/launch receipt and logs output, then checks PID liveness and result presence (`adapters_ext.py:189`). The runner calls its controller for submitted results (`adapters.py:136`); `agent_controller` uses a fresh command invocation per decision (`adapters_ext.py:223`). There is no structured in-flight progress API, continuous supervisor or native persistent acpx controller role.

Add a runner-owned progress API, for example `progress emit`/`progress show`, with append-only, ordered events committed through the ledger. Workers should call the API, not directly edit the ledger. Validate active attempt, sequence and packet/workflow identity. Keep progress outside definition digests. Suggested event fields:

- event ID/sequence and server timestamp;
- bundle, run, node, attempt and worker/session identities;
- event kind: heartbeat, milestone, check-result, question, blocker, checkpoint;
- concise operation/next action and artifact references;
- evidence digest and validation status for a claimed milestone;
- last model/tool activity and usage when supplied by the adapter.

Keep liveness, worker assertions and independently verified progress distinct. A periodic heartbeat proves only that a worker can report. Repeating “working” cannot reset the time since the last verified milestone. A log tail is diagnostic material, not completion evidence. Preserve a bounded event view for controllers rather than feeding them full tool transcripts.

Use three components with separate responsibilities:

1. **Deterministic runner:** ledger authority, eligibility, digest checks, budgets, approvals and idempotent effects.
2. **Supervisor service/loop:** watches progress and ACP lifecycle events; derives timeouts, missing heartbeats and stalled milestone signals; remains active even when the model is not producing output.
3. **Optional persistent acpx controller:** interprets ambiguous events and proposes wait, request-checkpoint, ask-human, cancel, or successor-session actions. Proposals are checked by the runner against current revision and authority.

The controller can be its own acpx Pi session. It must not control safety by conversation memory or unrestricted ledger edits. Its decisions need IDs, expected ledger revisions, reason/evidence and bounded permissions. Competing controllers require ownership/fencing so only one action applies. Restarting the controller should reconstruct a compact view from the ledger.

A second queued acpx prompt is not guaranteed to interrupt an active turn. Use supported cancellation/control mechanisms and explicit checkpoint handling; after cancellation reconcile possible side effects before resuming. Keep human approvals, recoveries and budget extensions under their existing authority rules. Automatic status escalation is not automatic permission to retry unknown effects.

## Recommended follow-on order

First correct acceptance defects and add behavioral regression tests. Then certify a live scope-to-draft-to-review workflow with the corrected prompts and explicit model selection. Add progress events and a deterministic supervisor before adaptive session rotation, so comparisons have measurable evidence. Next implement bounded group/role session reuse and checkpoint successor sessions. Add an acpx-backed advisory controller last, consuming the same event API and operating behind the runner's checks.

Use process-observations.md as the baseline. Measure verified-milestone latency, repeated reconstruction, context usage/cost when available, interventions, recovery correctness, final defects and orchestration overhead. A persistent group session is a parameter to test, not a conclusion established by the observed run.
