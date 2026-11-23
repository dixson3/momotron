# Validation evidence and implementation limits

## Supervised-execution acceptance

At `fdd1768`, the final reviewer recorded 390 passing tests, including four installation tests, and clean Ruff. The successor ledger records successful probe repair and final acceptance. The operator rejected the live authorization gate. Evaluation and rollout were skipped. [Ledger](../../.momotron/plans/supervised-execution-repair-2/execution/state.json) · [Accepted probe repair](../../.momotron/plans/supervised-execution-repair-2/execution/attempts/product@probe-fix%231/result.json) · [Final reviewer result](../../.momotron/plans/supervised-execution-repair-2/execution/attempts/product@final-acceptance%231/result.json).

## Repeat the local checks

From the repository root, run the following commands. Inspect the skip summary for unavailable optional dependencies. The PIM merge record gives the separate native-binding invocation.

```sh
uv run --frozen pytest -q -rs
uv run --frozen ruff check .
```

[Bootstrap lifecycle and installation](bootstrap.md) · [Planning and publication regressions](configurable-planning.md) · [PIM merge and native verification](../plans/pim-integration-merge/plan.md).

## Boundaries observed at supervised-execution review

The source review at `fdd1768` identified the following limits. Use the [architecture decisions](../architecture.md) for design context.

| Area | Observed behavior and consequence |
| --- | --- |
| Definition freeze | Ordinary freeze read the ledger and replaced the closure without holding the ledger lock across both operations. The first product claim could race with freeze. Keep execution quiescent during freeze. The review identified the window by inspection. |
| Planning | A branch could bypass staging even with a staging ancestor present. Keep staging on every path to publication. Resolving a new candidate after relocation may require the original custom process sources. After a start error, inspect `plan status` for partial initialization. |
| Schema and recovery | Version checks accepted boolean `true` and numeric `1.0` as version 1. An outstanding publication conflict prevented adoption despite the recovery message suggesting `plan adopt`. |
| Progress and handoff | Duplicate detection used a bounded event-ID history. Handoff proof comparisons used inline events, so archived evidence could fall outside a later comparison. |
| Advisor | The optional backend ran as a subprocess with the caller's OS permissions. Worker event text could expose paths. Concurrent calls could lose a counter update. A passing probe covers its exercised cases. |
| Trial accounting | The evaluator had to reserve sends, suspend the parent, verify the child definition and apply its gate. Callers needed to supply unique reservation IDs. |
| Review and sessions | Role prompts guided review classifications. Human labels relied on trusted callers. Independent review with the current adapter required a fresh conversation supplied by the harness. |

Live comparative efficacy, resilience to provider failures and power-loss recovery were outside this acceptance run. Python 3.12 results belong to the earlier bootstrap and planning snapshots.
