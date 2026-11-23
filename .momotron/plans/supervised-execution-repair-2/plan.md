# Supervised execution — repair successor 2

Status: **draft; requires review and approval before execution.**

Second and final authorized repair successor. Predecessor `supervised-execution-repair-1`
accepted eight implementation tasks, then its independent final acceptance failed on one
BLOCKING finding: the advisor capability probe certified backends that timed out, crashed or wrote
no/malformed output (B1). Its evidence is provenance under [references/predecessor/](references/predecessor/).

| Step | Purpose |
| --- | --- |
| `probe-fix` | Fail closed unless the probe completes with parseable output, then apply the canary checks; direct regression tests ([contract](plan-assets/repair-2-contract.md)) |
| `final-acceptance` | One fresh independent review, per [review-policy.md](plan-assets/review-policy.md) |
| `evaluation` | Unchanged frozen `supervised-live` process; authorize-live and rollout remain human gates |

Nonblocking follow-ups N1–N3 and deferrals D1–D3 are recorded in the contract, not blockers.
