# Issue texts for plan edn-run-stores

Written by issue `release`. None of these has been posted. Posting them is the operator's decision, after the work is pushed.

## Issue 16: closing comment

Run stores default to PIM's `edn:` backend as of the commits `7234246..4774553` on `main` (plan `edn-run-stores`).

**Part 1, the PIM build.** Momotron runs against PIM `acdfbbd` (`pim-plan-contract` 3). The `pim` CLI and the binding serve the same manifest digest.

**Part 2, the decisions this issue asked for.**

1. **`graph export`.** PIM #71 added an EDN store archive. `graph publish` exports it, `verify` and `inspect` read it through `offline:graph.edn`, and `restore` imports it into a fresh `edn:` store as a fork.
2. **Command receipts.** Momotron does not read them. Retries rely on attempt ids, invocation keys and result digests, which are graph state.
3. **Locking.** PIM's high-level handle now opens an EDN store per call. Momotron retries a lock timeout for at most 30 seconds per call and then reports `store-busy`.
4. **Whole-file fold.** Momotron never compresses a run store. The cost is measured and recorded in `docs/graph-runtime.md`; see the follow-up below.

**Also decided.**

- Ladybug stays selectable with config `pim.store`. A run keeps the backend recorded in its `run.json`, so existing Ladybug runs resume, publish, restore and rebuild as before. Runs are not converted.
- The layout is `runs/<id>/store/store.edn` with an inline log. The lock file stays beside it.
- `graph rebuild` refuses an EDN run (`rebuild-not-applicable`).
- An EDN run requires `backends.edn` to be writable with `runs` and `graph_export`. A binding without it is refused before a store is created or opened, and can still use Ladybug.
- New error codes for EDN runs: `store-busy`, `store-defective` and `store-write-unknown`.
- `Controller.settle` records a refusal only when PIM refused the submission. Before, any error during settle was recorded as a permanent refusal.

**Verification.** The suite passes on EDN by default with Ladybug covered (225 passed with `MOMOTRON_PIM_REQUIRE=1`). From a skill and CLI installed under a scratch HOME, a fresh project started, executed with the fake worker, published, verified, inspected and restored an EDN run, and a Ladybug run started by Momotron `108364d` was resumed, executed and published by the new code (27 checks, `evidence/release-verify.py`).

**Follow-up.** An EDN `controller-step` makes 47 PIM calls and took about 1.8 s on a 346 KB store, against 0.8 s on Ladybug. The proposed issue text is in `evidence/followup-step-cost.md`.

## Issue 10: comment

Run stores now default to PIM's `edn:` backend (#16). An EDN run store has no owner process, so the orphaned-owner question in this issue no longer applies to runs on the default backend.

- The owner entry points refuse an EDN store (`owner-not-applicable`).
- The shared test fixture checks after every test that no `pim-owner` serves a store under the test directory, and that each EDN store directory holds only `store.edn` and its lock.

The issue still applies to Ladybug runs, which remain selectable with `pim.store`. The suite keeps Ladybug tests for layout, owner lifecycle, rebuild, publish, restore and one end-to-end run, and those still start owners from the binding under test. The instrumentation this issue asks for (resolved owner executable, spawning test, teardown outcome) has not been added.

## Issue 13: comment

Run stores now default to PIM's `edn:` backend (#16). On an EDN run there is no owner connection to lose: each PIM call opens the store file under a lock. The failure reported here, `connection to owner lost` at the end of `graph execute --wait`, cannot occur on an EDN run.

This was not reproduced or fixed for Ladybug runs. A Ladybug run can still hit it, since a controller verb in another process can stop the owner that the waiting process is connected to. The suspected cause in this issue is unchanged and unconfirmed.

On an EDN run the waiting process can instead meet lock contention. It retries for at most 30 seconds per call and then reports `store-busy`, which means nothing was written and the verb can be run again.
