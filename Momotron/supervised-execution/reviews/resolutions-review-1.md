---
type: Review
okf_spec: MOMOTRON-PLAN
description: Applied revisions and focused verification before the second review run.
---
# Resolution record for review 1

All eight concerns were accepted. No implementation changes were made; these are plan/contract corrections. The first review ended revision-required before definition edits began.

| Concern | Applied correction |
| --- | --- |
| RT-1 | Plan tasks now reference frozen custom implementation-worker and implementation-reviewer roles in plan-assets. They authorize exact result/artifact destinations and bound-checkout inspection/tests; acceptance forbids source repair. Current-session dispatch avoids the generic acpx prompt. The planning-inputs task verifies rendered role permissions before acceptance. |
| RT-2 | Contract now defines one durable authorization ID, fixed deadline, locked pre-dispatch reservations and conservative uncertain-send accounting shared across smoke/arms/controller/retries/restarts. Operator waits consume the total deadline; paused workers release active attempt leases. Overruns remain recordable as truthful FAIL evidence. |
| RT-3 | Controller requires actual enforced tool/filesystem/shell/worker-launch denial, not just proposal validation. Unsupported capability means rules-only fallback. Adversarial capability probes are explicit deliverables. |
| RT-4 | Frozen evidence checker /2 cross-checks the actual gate and runner budget, requires two fixture slots per arm, acknowledged models, distinct dispatch reservations, local receipts/logs and explicit metrics. PASS requires actual smoke plus all six fixture runs and no budget violation. Lower limits are authoritative; failed evidence remains reportable. |
| RT-5 | Bounded sessions require finite task-count fallback; comparison uses max_tasks_per_generation=1 and requires distinct predecessor/successor IDs and a verified checkpoint for each fixture. |
| RT-6 | Independent acceptance now has one attempt. Failure stops execution and requires an operator-approved successor with assigned implementation repair and fresh acceptance; at most two repair successors before explicit re-scope. No retry of a read-only reviewer as a repair mechanism. |
| RT-7 | Live work moved into frozen supervised-live process with explicit approve/reject edges. Reject skips both evaluator and rollout. |
| RT-8 | Integration must implement durable parent/child/gate handoff, manual-only decision interface, suspend/resume without prompt replay and enforced capability separation. Missing support, refusal or timeout yields NOT_RUN/INCONCLUSIVE; worker actor strings cannot supply approval. |

## Verification performed

- `momotron freeze` and `validate`: valid, no problems or warnings, includes planning-review and supervised-live closures.
- Ruff on frozen check-evidence.py: passed. YAML lint on plan and live process: passed.
- Actual runner gate probes in temporary copies of this bundle: synthetic setup marks only prior implementation tasks complete; reject makes evaluator and rollout skipped, approve makes evaluator ready. No worker/model was dispatched and no real gate was approved.
- Evidence checker synthetic fixtures: complete manifest accepted; missing fixture, wrong model, missing receipt, lower-limit breach under PASS, counter mismatch, reset deadline and unexercised rotation rejected; truthful overrun FAIL accepted. These fixtures verify validator behavior, not actual live evidence.

No live calls, product execution or final approval occurred. A fresh Momotron review must decide whether these changes are sufficient.
