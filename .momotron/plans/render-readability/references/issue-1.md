## Problem

The new Mermaid/BPMN plan rendering makes nested planning workflows difficult to understand. In a real rendered plan, repeated start/end events, a very wide horizontal layout, and incomplete visible decision outcomes make it hard to distinguish execution structure from rendering artifacts.

Observed with renderer commit `a966e71` (`feat: render plan diagrams with Mermaid and bpmn-js`) while rendering a plan that consolidates two skills. Its product graph is a simple five-task sequence, but the expanded planning and review diagrams appear substantially more complicated.

## Observed behavior

- **Nested process boundaries disappear.** Recursive graph expansion includes each subprocess's start and end nodes. The BPMN projection places them into one process without visible subprocess containers. The planning diagram consequently displays five start/end pairs. An internal `end` appears to terminate the workflow even when control continues into another subprocess.
- **Horizontal diagrams become excessively long.** The planning SVG measured approximately **4,940 × 124 pixels**; the revision diagram measured **1,940 × 124 pixels**. Reading requires substantial horizontal scrolling. BPMN layers are positioned along x, and the Mermaid overview uses `flowchart LR`.
- **Some decision outcomes are invisible.** `pass`, `revise`, and `approve` labels are present in both the generated source and visible SVG; this is not a general label-loss bug. However, human gates declare `reject` outcomes without explicit continuation edges because rejection terminates the run. The renderer therefore omits rejection from the visible flow.
- **Single-continuation gates still show routing diamonds.** The graph's branching predicate treats a gate with any outcome-bearing edge as branching. The projection adds a diamond even when it draws only an `approve` continuation, visually implying another choice without showing it.
- **Generic end labels conflate different meanings.** Finishing a subprocess, finishing a review, approving a plan, and completing implementation are difficult to distinguish.

Inspection of the underlying definitions found no duplicate node IDs, dangling edges, or unreachable nodes across the seven process graphs examined. Each individual process has one start and one end. The reported confusion is primarily in how the expanded graph is presented, not evidence that the product plan itself is structurally incorrect.

## Reproduction

1. Use the default planning workflow, which composes scope, investigation, drafting, and review-handoff subprocesses.
2. Create a plan with several sequential product tasks, run planning and a review, and optionally create a revision round.
3. Run `momotron render <plan>` and open the generated `plan.html`.
4. Inspect the planning diagram's repeated start/end events, horizontal extent, and the approve/reject gate representation. Compare the expanded planning view with the much simpler product dependency graph.

## Suggested changes

1. Default to a **top-to-bottom overview**, with the product task sequence prominent and planning/revision/review detail secondary. Vertical orientation should be accompanied by hierarchy, rather than merely rotating a large flattened graph.
2. Preserve process hierarchy using named subprocess containers or collapsed subprocesses with expandable/separate detail views. Each displayed process should have a clear entry and exit.
3. Label every decision branch. Show outcomes such as `reject` as explicit display-only terminal paths (for example, “Rejected — awaiting operator action”) when the runner handles them without a graph continuation. These projections must not invent executable edges or alter runner semantics.
4. Only show routing diamonds where the displayed diagram actually contains multiple outcome paths; keep execution's branching semantics separate from presentation decisions.
5. Distinguish subprocess completion, review completion, plan approval, and implementation completion in labels.
6. Show revision as a separate operator-authorized transition: a `revise` verdict requests changes and ends the current review; it must not imply an automatic editing loop.

## Relevant implementation

- [`diagram_sources.py`](https://github.com/dixson3/momotron/blob/a966e71/skills/momotron/scripts/momotron_lib/diagram_sources.py): flat BPMN process projection, horizontal coordinates and edge routing, display-only routing diamonds, and Mermaid `LR` direction.
- [`graph.py`](https://github.com/dixson3/momotron/blob/a966e71/skills/momotron/scripts/momotron_lib/graph.py): recursive subprocess expansion and the execution branching predicate. These explain the inputs to rendering; the execution semantics should remain intact.
- [`diagrams.py`](https://github.com/dixson3/momotron/blob/a966e71/skills/momotron/scripts/momotron_lib/diagrams.py): native SVG annotations and outcome metadata.

## Acceptance criteria

- The default nested planning workflow is readable without a multi-thousand-pixel horizontal strip.
- Internal process exits cannot be mistaken for the end of the overall workflow.
- Every displayed decision exposes its possible outcomes, including terminating rejection, with clear labels.
- A revise outcome does not imply an unauthorized automatic revision loop.
- Native node details, keyboard navigation, ledger status, comments, and downloadable Mermaid/BPMN sources continue to work.
- Rendering changes do not modify plan definitions, approval state, or execution behavior.

