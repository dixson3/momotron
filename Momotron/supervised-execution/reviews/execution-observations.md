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
