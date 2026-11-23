# Execution observations (review-side, outside the frozen definition)

Observations from the acpx Pi execution session (current adapter). Not authoritative; the
ledger is.

## lifecycle-safety (product:lifecycle-safety#1)

- Session continuity: this node spanned several conversation segments delivered as pasted
  transcripts of the prior session's activity. Each resume re-verified checkout and ledger
  state before acting; no edits were lost or duplicated. Repeated re-verification consumed
  context without new information — a cost the structured progress API is meant to remove.
- Tool output truncation: the context tool cut reads of large files/outputs; work
  proceeded through small slices. The read tool once reported `planning.py` as 1 line
  (spurious; `wc` showed 1251).
- pi-lens: reported a pre-existing type finding in `runner.is_human` as blocking (fixed in
  scope); flagged "thrashing" for three distinct successive edits (false positive);
  reformatted application source `adapters.py` after an edit. No frozen file was modified
  (verified with `git diff` on plan.yaml, plan-assets/, processes/ at each resume).
- Deviation: plan.yaml replacement changed from move-aside to a single atomic rename because
  the bundle derives its ledger identity from plan.yaml; a crash in the gap made the bundle
  unloadable. Found by the new boundary tests.
- Ruff format is not enforced repo-wide (28 files pre-existing unformatted); only the new
  test file was formatted.

## planning-inputs (product:planning-inputs#1)

- Frozen-plan gap: reviewer nodes (`safety-acceptance`, `final-acceptance`) inherit the
  product default `edit-working-dir`, so their rendered `write_scope` grants the working
  directory. Read-only review depends on the reviewer role text and on launching the reviewer
  with read-only source permissions. Not changed (plan.yaml is frozen); reviewers must be
  launched read-only with explicit result/artifact output paths.
- Compatibility change: `references/request.md` is now byte-exact (no appended newline);
  `test_e2e.py` assertion updated. `--request <existing path>` no longer reads the file.
- The baseline binding probe still reports `binding-unknown` after the fix; that is correct
  because the default workflow uses no `repo`. The reviewer's override scenario is covered in
  `tests/test_planning_inputs.py`.
- pi-lens autofixed (ruff) the new test file and reformatted `runner.py`/`adapters_ext.py`
  (application source, not frozen). Frozen files verified unchanged via `git diff`.
- Session continuity: as before, each resumed segment re-verified the checkout; one
  observations append from an earlier segment never landed and was redone here.

## adapter-identity (product:adapter-identity#1)

- acpx capability discovery was done read-only: `acpx --help`, subcommand help and
  `acpx --format json pi sessions show <this session>`. The inspected record was this
  execution session itself (one prompt at 04:20, still running); no new model call was made.
- The installed acpx (0.22.0) reports `acpSessionId`, `acpxRecordId`, `acpx.current_model_id`,
  `acpx.available_models` and `acpx.config_options` (model selection via a `model` config
  option); no separate native agent session ID is exposed.
- Output volume: the session record is ~48 KB (652 advertised models), which exceeded the tool
  output limit twice; receipts therefore store a model count, not the list.
- A test raced the background prompt launch (StopIteration); fixed with an explicit wait and
  re-run three times.
- pi-lens reformatted `adapters_ext.py` (application source). Frozen files unchanged.

## safety-acceptance (product:safety-acceptance#1) — FAIL, execution stopped

- Reviewer: a fresh general-purpose subagent with no inherited conversation context,
  launched with read-only source authority and explicit write permission for result_path and
  artifact_dir only. It ran ~576 s, 61 tool uses. A sha256 snapshot of skills/, tests/, docs,
  SPEC/README and the frozen plan files was identical before and after the review; the ledger
  was untouched by the reviewer.
- Verdict FAIL: F1 (medium) cancel/revise/adopt are not refused during an unreconciled
  publication conflict, contrary to SPEC 014.c1 (planning.py:1107/1146/1226 check only
  `publication`); F2 (medium) acpx cancel signals the recorded pid without a host check
  (adapters_ext.py:414); F3 (low) status reports process_alive without a host check.
  R1/R2/A1/A2/A4 confirmed fixed. Execution session spot-checked the cited lines exist; this
  is not a substitute review.
- Runner mechanics: the rules controller would decide `retry` for this failed result
  (max_cycles 1, cycles 0) and re-claim the reviewer, which the plan forbids. The execution
  session therefore submitted the result and applied controller decision `block` instead of
  calling `run`. The node is blocked; no further `momotron run` was issued.
- Gap for the successor: the frozen graph gives acceptance nodes rework budget 1, which the
  default controller treats as an automatic retry — the stop policy is enforced only by the
  executing session's discipline.
