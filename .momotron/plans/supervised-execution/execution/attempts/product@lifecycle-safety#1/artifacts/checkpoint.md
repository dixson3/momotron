# Checkpoint: lifecycle-safety (product:lifecycle-safety#1)

## Changes
- ledger.py: `Ledger.publication_locked()` (shared publish lock), `publication_block()`, `require_no_publication()`.
- runner.py: exclusion checks in open_review/start_review (before validation), claim, review/product submit and decide, gate, `_maybe_approve`, recover (only the conflicting publish attempt may be recovered, retry|fail only). `is_human` narrowing fix.
- planning.py: per-member old/new digests in the intent; fsynced, verified copies (`staged-tampered`/`backup-damaged`); atomic plan.yaml swap; directory members replaced via verified temp → aside → install → drop with dir fsync; `_normalize_member` resolves `.pubtmp`/`.pubold` against recorded digests; temp-file cleanup; conflict keeps exclusion until human recover. Cancel cancels bound reviews and closes open questions; cancelled questions cannot be answered. FAULT_HOOK test injection points.
- bundle.py: `freeze` holds publish lock and refuses during pending/conflicting publication.
- adapters.py: `run` reports an unreconciled publication conflict as `blocked-human`.
- tests/test_planning_safety.py (new, 31 tests): deterministic R1 interleaving; real separate-process barrier (publisher paused, competitor refused, freeze waits); R2 cancel at gate, stale result/decision, standalone review untouched, questions closed; crash at all 12 apply boundaries; SIGKILLed publisher at 4 boundaries recovered by another process; pre-intent crash; damaged temp; unresolvable mixtures; damaged staged copy; copy verification; legacy intent.
- SPEC.md REQ-MOMO-014.c1 and .e cancel text; docs/architecture.md "Publication exclusion".

## Commands (actual exit codes)
- baseline repro (repro-r1-r2.sh): exit 0, R1/R2 reproduced (baseline-repro.log)
- baseline `uv run pytest -q -x`: exit 0, 236 passed (baseline-full-suite.log)
- post-fix repro: R1 competing start_review refused `publish-pending`; R2 child `cancelled`, approve refused `no-review` (post-fix-repro.log; script exits 1 because its approve call now raises — expected)
- `uv run pytest -q tests/test_planning_safety.py tests/test_planning.py tests/test_runner.py`: exit 0, 77 passed (check-lifecycle-safety.log)
- `uv run pytest -q`: exit 0, 267 passed (full-suite.log)
- `uv run ruff check skills tests`: exit 0 (ruff.log)

## Unresolved / limitations
- Process-kill tests do not certify power-loss durability; fsync semantics depend on the filesystem.
- planning.py not `ruff format`-clean (repo-wide 28 files already unformatted; format not enforced).
- Planning-run submits are allowed during a pending publication (they don't touch the definition).

## Next
planning-inputs: planning bindings, literal requests, consistent packet permissions.
