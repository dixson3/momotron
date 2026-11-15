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
