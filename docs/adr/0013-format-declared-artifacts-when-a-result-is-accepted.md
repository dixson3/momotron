# 0013 — Format declared artifacts when a result is accepted

**ADR-013 · Accepted and implemented · Python CLI.** Migrated from `99b23b1` (original date unknown where unstated).

Requirements: REQ-MOMO-008

The controller takes the sha256 of each artifact a worker declares when it accepts the reply. Formatters configured under `format` in `.momotron/policy.json` run in that acceptance path, immediately before the digests, so the accepted digest is of the formatted bytes. The [graph runtime guide](../graph-runtime.md#formatting-declared-artifacts) describes the key, the failure cases and the record in `attempt.json`.

Formatting is not a tool step of the `plan-task` process, for three reasons. A step after the worker's task would run after that task's result and digests were accepted. Tool arguments are single values and cannot carry the list of declared files. And a change to the process changes the pinned inputs of every run. The cost is that formatting is not a graph step: its evidence is in `attempt.json`, not in the journal.

Files under `.momotron/` are plan data and are never formatted. Initial publication reports drift from the latest accepted declarations. With a workspace, `--refuse-drift` rejects changed accepted bytes. [Verified publication](../graph-runtime.md#drift-since-acceptance) also checks accepted evidence, HEAD and the remote ref, including on interrupted retries after the terminal record. An ordinary retry after that record uses indexed drift. Once publication completes, a repeat verifies the archive and returns stored drift and delivery evidence. Current delivery requires fresh checks.

## Contract and evidence

[execution](../specs/execution.md)

- [Execute under the selected controller](../requirements-matrix.md#req-momo-008)

Source history for the migrated text (Git blame at the migration base) · `8a21b5352b`, `ad9e9f0fd4`.
