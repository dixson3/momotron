# Follow-up issue text: reduce PIM calls per step on EDN run stores

Written by plan `edn-run-stores`, issue `tests`. Not posted; the operator decides whether to open it.

## Title

Reduce PIM calls per controller step and observation on EDN run stores

## Summary

On an EDN run store every PIM call reads and folds the whole store file. A `controller-step` makes 47 PIM calls and an `observe` makes 20 on the execute test plan (three epics, three issues), so a step costs about 1.8 s on a 346 KB store with 82 commands. The same step on Ladybug costs about 0.8 s. The store grows with every command, so the cost of a run grows roughly with the square of its command count.

## Measurement

Measured on 2026-12-11 with PIM `acdfbbd`, on a machine under load, by `tests/test_graph_execute.py::test_the_cost_of_a_step_on_a_completed_run_is_measured`.

| | EDN | Ladybug |
| :-- | --: | --: |
| Store size | 346 KB (82 commands) | 10.2 MB |
| `controller-step`, 47 PIM calls | 1.8 s | 0.8 s |
| `observe`, 20 PIM calls | 0.75 s | 0.33 s |
| One `node_list` call | 37 ms | 12 ms |

## Why it matters

- The controller lease lasts 60 seconds. A step that approaches it ends in `controller-fenced`.
- A long run has many more commands than the test plan. This measurement does not cover one.

## Options

1. Read once per step. `Controller.state` makes one call for the node list and two per owner. A step could read the nodes, guards and runs once and answer the rest from that reading.
2. Read from one committed view. An `offline:` handle on the store file loads the graph once and answers many queries without a lock.
3. Ask PIM for a call that returns the state a step needs in one reading.
4. Compress a store after its run is published. Compression discards per-event history, so it cannot happen before publication.

## Acceptance

- A `controller-step` and an `observe` on the measured store each take less than one second on EDN.
- The number of PIM calls per step does not grow with the number of owners, or the growth is stated.
- The measurement is repeated on a store with at least 1,000 commands and recorded in `docs/graph-runtime.md`.
