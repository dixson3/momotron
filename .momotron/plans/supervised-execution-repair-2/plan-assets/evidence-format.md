# Evidence format, revision 2

Write evidence under the executing attempt's artifact_dir, with local logs/receipts beneath that directory. The frozen check-evidence.py enforces structural requirements and reads actual runner authorization state for trials. It does not prove raw claims true; independent inspection and human rollout decisions remain required. Never include credentials or raw environment/provider payload dumps.

## Independent acceptance

`acceptance.json` has schema `supervised-execution-evidence/2`, nonempty summary, verdict PASS, independent_session true, findings list, and nonempty checks. Each check includes argv (list), actual integer exit_code and a local log filename. PASS requires every exit code zero and no unresolved medium/high finding. Findings have severity/evidence/impact/disposition. Record tree identity and environment in summary/artifacts. Failed acceptance stops this plan and requires the documented successor repair route; the reviewer is not an implementation repair worker.

## Authorization and durable budget

The operator-supplied evidence at `evaluation/authorize-live` is a JSON object:

```json
{
  "schema": "supervised-live-authorization/1",
  "id": "operator-chosen-unique-id",
  "actor": "operator-name",
  "model_id": "full-adapter-advertised-model-id",
  "fixture_ids": ["fixture-a", "fixture-b"],
  "limits": {"prompts": 24, "seconds": 2700, "attempt_seconds": 600}
}
```

A lower authorized limit wins. Any monetary ceiling is additionally recorded in limits and enforced by the harness; unavailable cost telemetry blocks calls under a monetary ceiling. The operator uses the manual interface; workers do not author/approve this record. Copy the exact record to artifact_dir/authorization.json. The frozen checker compares it to the actual parent ledger gate evidence and actor/outcome.

The integration task must implement `state.trial_authorizations[id]` with `authorization` (exact object), `activated_at` (epoch seconds), fixed `deadline = activated_at + limits.seconds`, and `reservations` (mapping of unique reservation IDs to immutable dispatch accounting). Each reservation names `attempt_id`; `attempts[attempt_id]` stores `accounting_complete` and ordered nonoverlapping `segments` with kind active/suspended and numeric start/end epochs. The checker sums active intervals per attempt and compares the actual sum to the approved attempt_seconds limit; suspended time is excluded but still consumes the overall deadline. Unknown/incomplete accounting requires an explicit reason and prevents PASS. Shared smoke/arm/controller/retry reservations are persisted before dispatch; uncertain sends remain counted. Preserve this state across task retries, parent restarts and controller/session generations. Reauthorization requires the operator and does not erase previous spend. No automatic reset/refund. Add actual cost/attempt-time accounting and capability status to that record. Report recoverability is separate from live-work eligibility.

## Trial manifest

`trial.json` uses schema /2, summary, verdict PASS/FAIL/INCONCLUSIVE, nonempty checks with local logs, authorization (local JSON filename), prompt_count, ended_at (epoch), elapsed_seconds, violations list, smoke and arms. `prompt_count` must equal durable reservation count; elapsed time must equal ended_at minus the stored activation. Actual overruns must remain recordable as FAIL with violations; they cannot trigger a new live run just to obtain a green report. If calls occurred under a monetary ceiling without required telemetry, record cost_available false and cost_unavailable_reason in the runner budget and explicit FAIL violations; the checker accepts that truthful failure without requiring fabricated cost data. The launch prohibition remains unchanged. Per-attempt execution leases stop during human wait, while the overall authorization deadline continues. Safe shutdown and report-writing after deadline are allowed but measured.

Smoke contains status (PASS/FAIL/INCONCLUSIVE/NOT_RUN), reason, and for PASS a local receipt plus final_approval_pending true. Its receipt requires acknowledged model_id, child_bundle_digest, final_gate_pending true, at least three distinct worker_reservations found in the shared budget, and child_decisions identical to the runner's nonempty `trial_authorizations[id].child_decisions` records. Smoke dispatches cannot be reused as fixture-node dispatches. It must have reached actual final review approval through worker execution without approving/executing product work. The harness persists and mediates each child decision with parent/child/gate/digest identities, manual operator evidence and replay-safe suspension/resume. Actor strings supplied by a worker are not proof of human input. Lack of enforceable capability separation means smoke NOT_RUN/INCONCLUSIVE.

Arms contains exactly one entry per policy: fresh-per-attempt, persistent-group, bounded-group. Each entry has exactly two runs matching authorized fixture_ids, including NOT_RUN slots with reasons. Each run has status/reason. A PASS run additionally has:

- model_id equal to the authorized/acknowledged model;
- metrics entries for milestone_seconds, context_reconstruction, tokens, cost and interventions, each with explicit available boolean and value/reason as applicable;
- at least two distinct node records, each with id, reservation_id, local receipt, check_exit zero and local check_log;
- receipt JSON with reservation_id, model_id, model_acknowledged true, session_id and nonempty lifecycle_events;
- persistent-group: the same session across both nodes;
- fresh-per-attempt: distinct sessions;
- bounded-group: max_tasks_per_generation 1, distinct generations/sessions and local handoff JSON containing verified true, checkpoint_digest and distinct predecessor/successor session IDs present in node receipts.

Record fixture_input_digest, nonempty tool_versions mapping, nonnegative integer order and nonempty cache_confounds text in each PASS run. Metrics with available true require a non-null value; unavailable metrics require a nonempty reason. A total PASS requires smoke PASS, all six fixture runs PASS, budget compliance, no safety violations and all checks zero. Partial/absent runs are INCONCLUSIVE unless a defect warrants FAIL. Metrics unavailable from the provider stay unavailable; do not invent savings or infer reconnects from model prose.

The integration task must add negative fixtures for absent fixture runs, duplicate policies, nonexistent/escaping files, wrong model, fabricated gate authorization, missing lifecycle evidence, mismatched counts, changed deadlines, exceeded lower limits, unknown budget telemetry, missing rotation and honest overrun reporting. Also test the frozen evaluation graph's reject branch with actual runner transitions. No unresolved schema/runtime mismatch is waived by later human rollout review.
