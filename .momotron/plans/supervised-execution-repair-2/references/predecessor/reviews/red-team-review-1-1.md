---
type: Review
okf_spec: MOMOTRON-PLAN
description: Independent red-team review (review-1, attempt 1) of repair successor supervised-execution-repair-1 against its predecessor supervised-execution. Route pass; no high-severity concern.
---

# Red-team review: supervised-execution-repair-1 (review-1, attempt 1)

Inputs used: the packet, `plan.yaml`, `plan.md`, `plan-assets/` (repair-contract, execution-contract,
evidence-format, check-evidence.py, roles), `processes/supervised-live/`, `references/repair-request.md`,
`references/predecessor/` (execution-summary.json, accepted checkpoints, failed acceptance.json and
probes), the predecessor `plan.yaml` for a structural diff, and the runner's `allowed_operations` /
`retry` handling to judge permissions and the stop policy.

## What was verified

- Structural diff against the predecessor `plan.yaml`: only `id`, `motivation`, `successor_of`,
  criteria C1-C3 `verified_by`, the replacement of `lifecycle-safety` / `planning-inputs` /
  `adapter-identity` by `safety-repair`, the `safety-acceptance` description / attachments /
  `depends_on` / `allowed_operations`, and `final-acceptance` `allowed_operations` changed.
  `progress-events`, `supervisor`, `bounded-sessions`, `advisory-controller`, `integration`,
  `evaluation`, scope, epics, criteria texts and all other checks are identical.
- `execution-contract.md`, `evidence-format.md`, `check-evidence.py`, `roles/`, `live-process/` and
  `processes/supervised-live/` are byte-identical to the predecessor. Authorize-live and rollout gates
  are unchanged; `references/repair-request.md` keeps them unauthorized.
- Provenance is recorded, not re-claimed: no successor node reports the three predecessor tasks as
  succeeded (`repair-contract.md` "Provenance").
- Reviewer permissions: with explicit `allowed_operations: [read-bundle, write-artifacts]` the runner
  drops the default `edit-working-dir` (runner `allowed_operations`), so acceptance reviewers cannot
  edit application source. This is the correct direction.
- No machine-specific absolute paths in `plan.yaml`, `plan.md`, `plan-assets/`, `context.md`,
  `index.md` or `references/repair-request.md`; the checkout is reached through the `repo` binding.
- The predecessor probe `probe_cancel_host.py` signals only a `sleep` child it spawns itself, so the
  required pre-repair baseline run is safe.
- Conformance pass (`reviews/conformance-20261115T151203324667Z.md`) reported no concerns, so none
  are left unaddressed.

## Concerns

| id | severity | evidence (file / key) | suggested resolution |
| --- | --- | --- | --- |
| RT1 | medium | `plan.yaml` `steps[safety-repair].checks[repair-regressions]` runs only existing suites (`test_planning_safety.py`, `test_acpx_sessions.py`, `test_planning.py`, `test_adapters.py`). These already pass on the unrepaired code (predecessor `acceptance.json` summary: targeted 58 passed, full suite 294 passed). Nothing mechanical checks that F1/F2/F3 regression tests were added or that the post-repair probe logs show refusal / `signalled: false` (`repair-contract.md` "Evidence required"). `safety-repair` can therefore be accepted without fixing anything; only the independent `safety-acceptance` catches it. | Add a check that fails on unrepaired code, e.g. `pytest -q -k "publication_conflict or cancel_foreign or process_alive"` against named tests the contract requires, or a small script that reruns the adapted probes and asserts refusal, unchanged revision/digest and no signal. Alternatively require the checkpoint to name the new test ids and have `safety-acceptance` confirm each one fails on the predecessor tree. |
| RT2 | medium | `plan-assets/check-evidence.py` `review` mode requires only `verdict == PASS`, `independent_session is True` (self-asserted) and all findings low/info. An `acceptance.json` with `findings: []` passes; nothing requires F1/F2/F3 to appear with a resolved disposition, the predecessor probes to be listed in `artifacts`, or sections 1-3 coverage. The "review all of sections 1-3" and "rerun the predecessor probes" requirements in `steps[safety-acceptance].description` are instruction-only. | Add a repair-aware evidence check for `safety-acceptance` (new script or extra mode) that requires findings or checks for F1, F2 and F3 with resolved dispositions, the rerun probe logs among the artifacts, and a per-section (1, 2, 3) entry. Keep the existing `review` check unchanged for `final-acceptance`. |
| RT3 | low | F3 is `low` in predecessor `acceptance.json`; `check-evidence.py` `review` accepts open `low` findings. `safety-acceptance` can PASS with F3 still unfixed even though `repair-contract.md` assigns it to `safety-repair` and the operator asked for F1-F3 to be repaired. | State in `safety-acceptance` (or the RT2 check) that an unresolved F3 fails the node, or record explicitly that F3 may be deferred and where it is tracked. |
| RT4 | low | The replaced tasks' checks ran `tests/test_runner.py`, `tests/test_planning_inputs.py`, `tests/test_skill.py`, `tests/test_e2e.py` and `tests/test_schema.py` (predecessor `steps[lifecycle-safety/planning-inputs/adapter-identity].checks`). `safety-repair` drops all of these, and `safety-acceptance` adds back only `test_planning_inputs.py`. F1 changes `planning.py` transitions that runner/e2e paths exercise, but the full suite and `ruff` first run at `integration`, four tasks later. | Add `uv run pytest -q` and `uv run ruff check .` to `safety-repair` or `safety-acceptance` so the safety gate certifies the whole tree, as the predecessor's reviewer did voluntarily (`full-suite.log`, `ruff.log`). |
| RT5 | low | `rework.max_cycles: 1` on `safety-acceptance` / `final-acceptance`; the runner's `retry` decision permits one re-dispatch while `cycles < rework`. The one-attempt rule exists only in prose (`repair-contract.md` "Stop policy", `plan.md`, the step description). | Acceptable given the schema minimum, the explicit documentation, and the ledger recording every decision. The executing session should record `block` (not `retry`) on a failed acceptance; a later schema change could allow `max_cycles: 0` or a `no_retry` flag. |
| RT6 | low | Application source is untracked in git (predecessor `acceptance.json` summary; `tree-identity.txt`). `safety-repair` must run the probes "against the unrepaired checkout" but does not verify that the checkout still matches the predecessor-reviewed tree, does not snapshot it before editing (no git rollback), and defines no branch if the baseline probes fail to reproduce. | First step of `safety-repair`: compare reviewed-file sha256 values against `references/predecessor/failed-safety-acceptance/tree-identity.txt`, snapshot those files into the artifact dir, and stop for the operator if the hashes differ or a baseline probe does not reproduce. |
| RT7 | low | `plan.md` says "All remaining tasks (`progress-events` through `final-acceptance`), their checks ... are unchanged", but `steps[final-acceptance].executor.allowed_operations` was added (listed in the change table above that line). Separately, `execution-contract.md` (line 15) requires the planning-inputs task to verify rendered packet permissions before any acceptance node. That verification is predecessor provenance and did not cover the new explicit reviewer `allowed_operations`. | Reword `plan.md` to "unchanged except reviewer permissions". Have `safety-acceptance` record its own rendered `write_scope`, confirming it contains no working-directory entry, as part of the section 2 re-review. |
| RT8 | low | `criteria[C2].verified_by: [safety-repair, safety-acceptance]`, but `safety-repair` does not touch planning inputs and its check omits `tests/test_planning_inputs.py`. The C2 trace points to a node that verifies nothing about C2. | Either add `tests/test_planning_inputs.py` to `repair-regressions` or trace C2 to `safety-acceptance` only, with a note that C2's implementation is predecessor provenance. |

## Verdict

Route: **pass**. No high-severity concern. The repair is bounded to F1-F3, provenance is not
fabricated, retained tasks, checks and live gates are unchanged apart from tighter reviewer
permissions, and a fresh independent acceptance with a stop-on-failure rule gates further work. RT1
and RT2 are the main weaknesses: whether F1-F3 are fixed, and whether sections 1-3 are re-reviewed,
is enforced by the reviewer's instructions rather than by checks.
