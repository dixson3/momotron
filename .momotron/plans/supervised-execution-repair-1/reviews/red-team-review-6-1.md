---
type: Review
okf_spec: MOMOTRON-PLAN
description: Independent red-team review 6 of supervised-execution-repair-1 after the operator's "good enough" criteria change, applying plan-assets/review-policy.md to the review itself.
---

# Red-team review 6 (supervised-execution-repair-1)

Verdict: **pass**. No BLOCKING finding.

## Questions answered

- **Can `safety-repair` and `safety-acceptance` be satisfied by a correct repair?** Yes.
  - The RT5-1 lint blocker is resolved. `repair-contract.md` "Enabling change" authorizes `[tool.ruff] extend-exclude = ["Momotron", ".momotron"]`, so `ruff check .` (and `test_ruff_clean` inside `full-suite`) no longer sees review fixtures saved in the bundle.
  - Every test file named in `safety-repair.checks.repair-regressions` and `safety-acceptance.checks.remediation-tests` exists in the bound checkout (`tests/`). `tests/test_review_policy.py` is created by its own task.
  - The predecessor full suite ran in 77 s, within the 1200 s timeout.
  - `check-evidence.py review` accepts findings of severity `low` or `info` and rejects `medium`/`high`. That matches the `review-policy.md` mapping (NONBLOCKING maps to low, DEFERRED to info, BLOCKING to medium/high). No check is contradictory or impossible.
- **Can ordinary execution accept F1/F2/F3 unfixed?** No credible path was found.
  - The contract names concrete direct behavioral tests. F1: refused under pending and conflicted publication, ledger revision and digest unchanged, works after recovery. F2/F3: foreign-host, mismatched and unknown receipts are not signalled and not reported alive; a legitimately owned local process is cancelled.
  - A fresh reviewer with the predecessor probes as reference then examines the code. An unfixed F1-F3 would need weak tests and a reviewer who misses the code path. That is speculation, which the policy does not treat as a blocker.
  - F3, low in the predecessor, is now an assigned repair. This raises the bar rather than lowering it.
- **Were original tasks, checks, criteria or gates weakened?** No.
  - A structural diff against the immutable predecessor `plan.yaml` shows the following:
    - `lifecycle-safety`, `planning-inputs` and `adapter-identity` were replaced by `safety-repair`. They are recorded as accepted provenance in `references/predecessor/accepted-checkpoints/` and are not re-reported.
    - `safety-acceptance` gained checks: `remediation-tests` grew from 3 to 9 files, and `independent-evidence` is retained.
    - `progress-events` through `final-acceptance` are unchanged apart from the dependency now pointing at `review-policy` and an explicit `allowed_operations` on the reviewers.
    - `evaluation` keeps the same `supervised-live` process. `processes/` are byte-identical to the predecessor, so `authorize-live` and `rollout` gates are retained.
  - C1-C8 text is unchanged. C2 gained `final-acceptance` as a verifier. C9 was added.
  - `execution-contract.md`, `evidence-format.md` and `check-evidence.py` are unchanged.
- **Is `review-policy` bounded and testable?** Yes.
  - It edits named files only: the red-team role, the reviewer role, SPEC.md, architecture and SKILL.md.
  - It explicitly adds no new subsystem or gate.
  - It has a pytest check (`tests/test_review_policy.py`, `test_skill.py`, `test_processes.py`) and `rework.max_cycles: 2`.
  - Lint and the full suite are picked up at `integration`, and C9 is re-verified at `final-acceptance`.
- **Machine-specific paths?** None in `plan.yaml`, `plan-assets/` or `processes/`. The only match is the detection regex in `conformance.py`. The checkout is the abstract `repo` binding.
- **Conformance concerns?** The dependency conformance pass (`reviews/conformance-20261115T165059980885Z.md`) reports none.

## Findings

| id | class | severity | evidence (file and key) | consequence | minimum fix |
| :-- | :-- | :-- | :-- | :-- | :-- |
| RT6-1 | NONBLOCKING | low | `plan.yaml` `safety-acceptance.description` ("Examine the actual patch"). In the bound checkout `git ls-files` tracks only `docs/plans/...` and `Momotron/...`. `skills/`, `tests/`, `SPEC.md`, `docs/architecture.md` and `pyproject.toml` are untracked, so `git diff` shows no patch. `references/predecessor/failed-safety-acceptance/tree-identity.txt` gives pre-repair sha256 values but not content. | The reviewer can still review the current F1-F3 code paths and tests directly, so the verdict is not at risk. The reviewer cannot see a before/after diff and must find the changed hunks by reading. | Optional: `safety-repair` saves a unified diff of the files it touched (or copies of the pre-edit files) under its artifact_dir and lists it in the checkpoint. Do not add a parser or gate for it. |
| RT6-2 | NONBLOCKING | low | `plan-assets/deferred-live-cases.md` (L1-L3, L6), `plan.yaml` `evaluation.description`, `processes/supervised-live/agents/evaluator.md` and `process.yaml` `evaluate.description` (frozen, unchanged). The frozen evaluator and node text never reference `deferred-live-cases.md`. `integration.description` does not ask the trial harness to carry L1-L6 slots. | L4/L5 match the frozen smoke and policy comparison. L1-L3 and L6 may be absent from `trial.json` instead of being reported NOT_RUN. That reduces live evidence for adapter cancel/status. F2/F3 themselves are still covered by direct tests and the fresh reviewer, and the human `rollout` gate sees the gap. | Optional: one sentence in `integration.description` making the trial harness emit L1-L6 rows (PASS/FAIL/NOT_RUN) from `deferred-live-cases.md`. Otherwise the operator checks for them at `authorize-live`/`rollout`. |
| RT6-3 | DEFERRED | low | `repair-contract.md` F2 ("fingerprint recorded at launch, e.g. process start time and process group"). How to read process start time differs between macOS and Linux. | A fingerprint implementation that works on only one OS would leave cancel unsignalled (safe direction) on the other. | Named later checks: `final-acceptance` (supported-Python/install checks and contract review) and live case L1/L2. No plan change now. |

## Proportionality note

I propose no new verification. RT6-1 and RT6-2 duplicate independent checks that already exist (the fresh acceptance reviewer and the human `authorize-live`/`rollout` gates), and neither shows a way ordinary execution would accept an incorrect repair. Following policy rule 5, this is the one fresh review after simplification. It finds no blocker, so the plan can go to the operator for approval.
