# 0012 — Keep run stores in EDN files by default

**ADR-012 · Accepted and implemented · Python CLI.** Migrated from `99b23b1` (original date unknown where unstated).

Requirements: REQ-MOMO-019

A new run keeps its EDN store at `store/store.edn` under its reported `run_dir`, with an inline log and no owner process. New runs use `run/` and historical runs retain `runs/` under the state base. `start` and `rerun` take the backend from config `pim.store`, which is `edn` unless it names `ladybug`. Every other verb takes the backend from the store DSN in `run.json`, so a run keeps the backend it was created on and Ladybug runs keep working. Runs are not converted between backends.

An EDN store needs no owner process. Momotron reuses a PIM read session for queries within a verb, opening a fresh view after a write or an external wait. Ladybug keeps its owner and per-call reads. The graph capability gate checks the required Python binding features as well as the manifest before opening a run store. See [step cost by store backend](../graph-runtime.md#step-cost-by-store-backend).

Momotron never compresses a run store. Compression keeps the resulting graph and discards the individual events, their actors and the command boundaries. A published run exports every command from genesis, and `result.edn` records whether the export does.

Momotron takes store identity, journal export, restore and lock timeouts from the PIM binding. It reports a lock timeout, a defective file and an unknown write outcome as `store-busy`, `store-defective` and `store-write-unknown`. It retries a lock timeout within the configured budget. PIM's structured contract codes determine whether settlement records a final refusal or fails the attempt so the task can retry.

**Local run records.** The [published run directory](../graph-runtime.md#layout) stays local. Its export, index and pinned evidence support offline verification and restore. The live store, controller lease, `control.json`, `snapshot.json`, `handoffs.json`, private process inventory in `owned/`, `attempts/*/verification.json`, partial export and transient files are outside the portable index. `momotron init` manages Git exclusions for new run data, and existing tracked history stays in the index. Retain verified records separately before removing worktrees.

## Contract and evidence

[publication](../specs/publication.md)

- [Record and verify portable runs](../requirements-matrix.md#req-momo-019)

Related decisions · [ADR-011](0011-use-the-pim-document-api-for-durable-graph-execution.md)

Source history for the migrated text (Git blame at the migration base) · `110d061960`, `3b7b17a4dc`, `4774553a42`, `ad9e9f0fd4`.
