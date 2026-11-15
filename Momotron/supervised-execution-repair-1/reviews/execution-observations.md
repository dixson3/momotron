# Execution observations: supervised-execution-repair-1

Review-side notes from the acpx Pi execution session (current adapter). Not authoritative; the
ledger is. The predecessor's observations are preserved at
`references/predecessor/execution-observations.md`.

## Successor creation and planning review

- Created with `momotron successor supervised-execution supervised-execution-repair-1`. The
  command copies the definition, resets execution state and appends one line to the
  predecessor's `log.md`. The predecessor `plan.yaml`, `plan-assets/`, `processes/` and
  `execution/` stayed byte-identical (checked with `git diff` after each step).
- Definition edits: three implemented safety tasks replaced by `safety-repair`; acceptance
  reviewers restricted to `read-bundle`/`write-artifacts`; criteria re-traced;
  `plan-assets/repair-contract.md` added. The YAML dumper folds long tokens past yamllint's 120
  columns; two lines were re-wrapped by hand with parsed YAML verified identical.
- A dry run of the conformance script wrote a review file into `reviews/`; it was moved out
  before the real review so it would not read as review history.
- Review-1 (fresh subagent red-team) returned `pass` with two medium concerns: the repair
  task's checks could not fail without the repair (RT1), and the acceptance evidence check did
  not require F1-F3 resolved (RT2). Review-1 reached its approval gate; it was **not** approved
  or rejected (no human gate decision was taken). The definition was revised (named regression
  tests, `plan-assets/check-repair.py`, broader suites, C2 trace) and review-1 was superseded by
  the runner on the digest change. `check-repair.py` was exercised against fixtures built from
  the predecessor's real probe logs: unrepaired post-log fails, simulated repaired post-log
  passes, missing tree baseline fails, the predecessor's failed acceptance fails.
- The schema's minimum rework budget is 1, so the one-attempt acceptance rule remains enforced
  by this session (submit failure, decide `block`, never `run` into a retry).

## Reviews 2-5 and the review-cycle budget

- Review-2 (red-team revise, 1 high): the acceptance checker contradicted the frozen
  `check-evidence.py` for resolved medium findings. I had edited the candidate while review-2
  was still active; the edits were saved aside, the reviewed bytes restored (digest re-verified
  `56326952…`), review-2 finished its revise branch, and the edits were applied afterwards.
- Review-3 (revise, 1 high): `check-repair.py` parsed tool-version lines as file paths.
  It also found tree drift: `planning.py`, `tests/test_planning_inputs.py`,
  `tests/test_acpx_sessions.py` (and unhashed `tests/test_adapters.py`) were rewritten at
  2026-11-14 21:24:56, after the predecessor review, and are now `ruff format` clean. No action
  of this session explains it; a formatter run is the likely cause. Recorded in the contract.
- Review-4 (pass, 3 medium): not approved; medium gaps fixed first, review-4 superseded.
- Review-5 (revise, 1 high): reviewer fixture scripts inside the bundle break `ruff check .`
  and `test_ruff_clean`; resolved by assigning a `pyproject.toml` ruff `extend-exclude` for
  plan bundles to `safety-repair`. Probe checks now run the unmodified predecessor probes.
- Each revision's new self-test cases were run against the previous checker and failed there,
  passing on the revised one. The unrepaired checkout fails the runner-executed probes check.
- Candidate `6eb8b29d…` (commit 975c4be) is validated and frozen but unreviewed: `review start`
  returned `review-cycles-exhausted` (5 of max 5). Extending review cycles is a separate human
  decision; execution stopped for the operator.

## Simplification, review-6 and safety-repair

- Operator criteria change (over-fitting): bespoke gates archived to
  `references/archive/review-1-5-gates/`; review-policy task and deferred live cases added.
  pi-lens had reformatted the two committed checker scripts; they were restored to the committed
  bytes before archiving.
- Review-6 (the one authorized fresh review, started with `--extend`): pass, 0 BLOCKING,
  2 NONBLOCKING, 1 DEFERRED. Approved with James Dixson's recorded instructions as evidence.
- safety-repair: `repair.patch` and pre-edit copies saved for the reviewer (RT6-1). The pre-edit
  snapshot first broke `test_no_runtime_file_outside_skill_tree` (it contained a `momotron_lib`
  directory); flattened. A shell heredoc queued behind a long test run silently never executed;
  files were rewritten with the write tool.

## safety-acceptance (product:safety-acceptance#1) — PASS

- Fresh general-purpose subagent, foreground, read-only source authority; sha256 snapshot of
  skills/, tests/, docs, SPEC/README, pyproject and the frozen definition identical before and
  after. Verdict PASS: F1/F2/F3 resolved; N1-N3 nonblocking (recover does not verify restoration;
  CommandAdapter.probe pid-only; 1 s lstart resolution); D1 live acpx cancel/status (L1/L2), D2
  power-loss durability deferred. Runner checks remediation-tests and independent-evidence passed.
