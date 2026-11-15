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
