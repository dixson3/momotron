# product:projections#2 — hierarchical vertical projections

## Changes

- `skills/momotron/scripts/momotron_lib/diagram_sources.py`
  - `overview()` emits `flowchart TB` (was `LR`).
  - `Projection` gains `synthetic: dict[str, dict]` (default empty): renderer model ID → display-only
    metadata. `nodes`/`edges` remain canonical-only.
  - `bpmn(g)` is unchanged and remains the compatible entry point used by `render.render_svg` and
    `render_html` until the integration node adopts views.
- `skills/momotron/scripts/momotron_lib/diagram_views.py` (new, presentation-only). Most of it came
  from the interrupted attempt #1. This attempt verified it against real graphs and made one
  correction: a product gate with no dependents completes the run whatever is selected
  (`runner._derive_run_status`). Previously its reject outcome was drawn into
  "Implementation complete". Now approve leads to completion and every other declared outcome
  gets a display-only terminal ("Rejected — run ends with this decision recorded; operator
  action required"), joined through a routing helper.
- `tests/test_native_diagrams.py`: nine new regressions (listed below).

Not changed: `graph.py`, `runner.py`, `planning.py`, `render.py`, `diagrams.py`, assets, the
ledger, frozen definitions and installed skill copies.

## Interface for the integration node

```python
from momotron_lib import diagram_views as V
V.views(g: Graph, bundle=None, figure: str | None = None) -> list[View]   # parent-first
V.figure_views([(key, graph), ...], bundle=None) -> list[View]            # product figure first
V.hierarchy(g, bundle=None) -> (top_prefix, {prefix: Instance})
V.REVIEW_NOTE, V.PLANNING_NOTE                                            # explanatory text
```

`View` fields: `key`, `slug`, `figure`, `instance`, `parent`, `depth`, `title`, `process`, `entry`,
`exit`, `children`, `projection`; `View.to_json()` serialises these plus nodes/edges/synthetic.

### Identity mappings

- **Instance ID**: canonical node-ID prefix (`""` for product root, `planning/scope/`, `one/b/`).
  It is derived from `node.source.node`/`source.process`/`root` and checked against frozen
  definitions when a bundle is given. Repeated uses of one process are distinct instances. Repeated
  untitled siblings get a ` (<local id>)` title suffix.
- **View key**: `figure` for the top instance, otherwise `figure:<prefix without trailing />`
  (e.g. `product:two/b`, `planning:planning/scope`). This key is unique across figures.
- **View slug**: `figure` or `figure--v<n>` (hierarchy order); DOM/file-safe. Integration must
  still namespace element IDs per figure/view, because BPMN IDs repeat across views.
- **BPMN element IDs within a view**: `N<i>` canonical node, `F<i>` canonical edge,
  `S<i>` collapsed subprocess, `R<i>` router, `T<i>` terminal, `E<i>` completion,
  `X<i>` synthetic flow, `A0`/`X_note` note and association.
- `projection.nodes[N*] → canonical node ID`; `projection.edges[F*] → the actual G.Edge object`
  of the Graph (identity preserved).
- `projection.synthetic[id] → {"role": ..., "label": ..., ...}` with roles:
  `subprocess` (`instance`, `view` → child view key), `router` (`for`), `route` (`for`),
  `terminal` (`for`, `outcome`), `terminal-path` (`for`, `outcome`), `completion`,
  `completion-path` (optionally `for`, `outcome`), `note`, `note-link`. Synthetic entries never
  carry a canonical identity and must not become ledger, detail or comment targets.
- Partition invariant (tested): each canonical node appears in exactly one view (its own
  instance), and each canonical edge appears in exactly one view (the lowest instance containing
  both lifted endpoints). Edges into or out of a child instance attach to its `S*` shape.

### Semantics shown

- Routers come from displayed outcome paths, not `Graph.is_branching()`. A gate gets a router
  only when it has two or more displayed exits. Single-path gates get no diamond, and a plain
  gate edge is labelled "after any decision".
- Declared outcomes without a successor become display-only terminal paths. The wording depends
  on context: review approval gate "Rejected — review ends; operator action required"; planning
  "Rejected — planning round stops; operator action required"; product sink gate as above.
- Child view start/end: `Enter <title>` / `<title> complete — return to <parent>`. Parent flows
  out of a child: `<child> complete`, or "Review outcome returned" when the child contains a
  `review-candidate` builtin.
- Review root: "approve — review approved"; a non-approval path to end is labelled "Revision
  requested — review ends", with `REVIEW_NOTE` (the review never edits the plan; planning decides
  whether a budgeted revision round follows).
- Planning/revision roots with a candidate review carry `PLANNING_NOTE`, which matches
  `planning._advance`: revision continues only while budget remains, otherwise
  revision-exhausted; rejected, stopped or no review stops planning for an operator.
- Layout: layers run top to bottom with siblings side by side. Layer-skipping edges use lanes to
  the right of every shape. Event and gateway labels sit to the right of their shapes.

## Checks actually run

- `uv run pytest -q tests/test_native_diagrams.py tests/test_render.py` → 40 passed.
- `uv run ruff check .` → All checks passed.
- Read-only probes against the frozen render-readability bundle (product and review) and a
  temporary project running the default planning workflow. Every view built. Default planning
  views have a maximum BPMN extent of 596 units wide (scope view), and the planning root is
  336×988.

## New regressions (tests/test_native_diagrams.py)

`test_overview_is_top_to_bottom`, `test_nested_and_repeated_instances_get_distinct_bounded_views`,
`test_vertical_views_stay_narrow`, `test_terminal_product_gate_shows_every_outcome`,
`test_gate_with_missing_outcome_gets_router_and_terminal`, `test_single_path_decisions_get_no_diamond`,
`test_routing_is_from_displayed_paths_not_is_branching`,
`test_standalone_review_revision_ends_the_review`,
`test_default_planning_workflow_views_explain_budgeted_revision`.

## Limitations

- Views are not yet wired into `render.py`, `diagrams.py` or the assets (integration node). No
  browser, screenshot or 1440px/mobile evidence was produced here; widths are BPMN DI extents only.
- `_view_projection` has high cyclomatic complexity (a pi-lens advisory; Ruff does not select C90).
- The full suite was not run (the contract assigns it to final acceptance). `test_installation`'s
  required-file list does not include `diagram_views.py`. The file installs with the package
  directory, but the list could be extended during integration.
- The terminal wording for gateways (`<Outcome> — no successor; this path ends`) is only reached
  if a frozen definition declares a gateway outcome with no edge. No current process does this.
