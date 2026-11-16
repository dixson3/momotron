# product:integration#1 — product-first hierarchical views in the HTML

## Changes

- `scripts/momotron_lib/render.py`
  - Figures are built in this order: product, planning, revision, review. Each figure renders
    `diagram_views.views(g, bundle, key)`, so there is one BPMN SVG per process-instance view.
    `diagram_sources.bpmn()` is no longer used by `render_html` but still exists for
    compatibility.
  - Page order: plan summary → **Product** section (Views nav, Mermaid TB overview, product
    workflow) → **Planning, revision and review detail** section (planning status table, then
    planning/revision/review figures). Figure IDs `graph-<key>` and `#planning` are kept.
  - Root views are always open. Child views are nested `<details>` panels whose summaries show
    the title, the process and an aggregate state. Each panel shows "Within: …", an entry and
    completion explanation, and a per-view **Download BPMN** button keyed by the view slug.
  - `aggregate_state` / `_instance_state` factor out the old overview roll-up and also feed the
    status class on collapsed subprocess shapes.
  - Overview process steps get `details[sid].view`, so the details panel offers "Open process view".
  - `data.views` embeds `View.to_json()`. `diagram_sources` is keyed by `overview` plus view slugs.
  - Comment orphaning is unchanged: targets are checked against canonical `details` keys only, so
    synthetic IDs (for example `S0`) are orphaned.
- `scripts/momotron_lib/diagrams.py`
  - `interactive_svg(..., subviews=, figure=, label=)`: renderer IDs are namespaced per view slug.
    Canonical nodes keep `id="node-<id>"`, which is unique because of the partition invariant.
  - Synthetic elements get `data-synthetic=<role>` and `data-display-only="true"`, and never get
    `data-node-id`. Synthetic flows (`route`, `terminal-path`, `completion-path`, `note-link`) get
    class `flow-synthetic edge-<status>`. The status comes from the explained gate's recorded state
    and selection, so the selected reject path displays as active. Collapsed subprocess shapes get
    `role=button`, `tabindex=0`, `aria-controls` and `data-view-link`.
  - The SVG root carries `data-figure` and a descriptive `aria-label`.
- `scripts/momotron_lib/diagram_views.py`: the product sink-gate terminal wording was shortened to
  "Rejected — run ends, decision recorded; operator action required" (64 characters). The old
  74-character wording was cut by `_short` and lost "required" in the screenshot.
- `assets/render.js`: `reveal()` opens ancestor `<details>`. `openView(slug)` reveals, scrolls and
  focuses a panel's summary. `focusNode(id)` reveals a node before focusing it. View links and
  subprocess shapes respond to click, Enter and Space. `#view-…` and `#node-…` hashes work on load.
- `assets/render.css`: grid row span now covers the new section. Added styles for the nav, nested
  panels and `:focus-visible` outlines. Display-only helpers are dashed with
  `pointer-events:none`, so they never intercept clicks. Subprocess shapes show a focus/hover
  stroke. On mobile the planning table scrolls locally.
- Docs: SKILL.md, references/diagrams.md, README.md, SPEC.md (REQ-MOMO-009 .a/.b/.e) and
  docs/architecture.md describe the final behaviour.
- Tests:
  - `test_render.py`: the SVG parser aggregates by `data-figure`. The keyboard test opens the
    collapsed panel via the subprocess shape before focusing `p/g`. Added a `graph_json` helper
    (Optional typing).
  - `test_installation.py`: `diagram_views.py` added to the required-file list.
  - `test_native_diagrams.py`: two real-browser tests (below) plus an `_overflow` diagnostic,
    which is also used by the existing mobile assertion.

Not changed: graph.py, runner.py, planning.py, ledger and approval semantics, frozen bundle files,
installed skill copies, other attempts.

## Browser tests added (real Chromium via the existing `browser` fixture, network blocked)

1. `test_browser_nested_repeated_views_outcomes_and_panels`. The nested fixture has two `outer`
   instances, each with three `leaf` instances, and a terminal `ship` gate. In the temporary
   project the plan is approved, the run is driven, and `ship` is rejected. The test checks:
   - Byte snapshot of every bundle file except plan.html and index.md, before and after render,
     is unchanged.
   - Order: overview → product → process-detail. Nine product views, all collapsed. The nav
     lists every view. No element is both `data-synthetic` and `data-node-id`.
   - Both outcomes are visible. The reject terminal path is active and completion is inactive.
     The terminal has `pointer-events:none`. Details show "reject by tester".
   - Mouse opens "Outer one" from its shape, which carries `state-succeeded`, and focus moves to
     the panel summary. Keyboard opens "leaf (b)" with a visible 3px focus stroke. `two/b/work`
     stays hidden, showing the instances are distinct. Enter on `one/b/work` shows its details
     and selection. Contextual entry and exit labels are present.
   - A nav link opens a nested view in the other branch, including its ancestors.
   - The per-view BPMN download is `<slug>.bpmn` and `isExecutable="false"`.
   - Max view viewBox width is < 900. No horizontal overflow at 1440px or 390px. No network
     requests.
2. `test_browser_default_planning_workflow_and_comments`. Default planning workflow after
   `planning.start`. The test checks:
   - Comments on `planning/scope/scope-approval` and on synthetic `S0` produce 2 comments,
     1 orphaned, across a rerender. Bundle bytes are unchanged by the rerender.
   - Order: graphs → process-detail → planning → graph-planning → graph-revision.
   - The planning root shows "Review outcome returned" and the budgeted-revision note. Its width
     is < 900.
   - Keyboard nav opens the scope view, which shows "Rejected — planning round stops; operator
     action required". The gate details and the stored comment are shown, and the synthetic-target
     comment is listed as orphaned.
   - No overflow at 1440px or 390px. No network requests.

## Screenshots inspected (`screenshots/`)

- `planning-1440-root.png`: the planning root reads vertically: four collapsed subprocesses, then
  the end event and the revision-budget note. About 306 units wide. Labels sit beside shapes and
  don't overlap.
- `planning-scope-panel.png`: entry, three tasks, the scope-approval user task and a router, with
  approve leading to "Planning scope complete — return to Planning" and a dashed reject path
  leading to the display-only terminal.
- `nested-leaf-b-panel.png`: the "Within: Product plan › Outer one" breadcrumb and entry/exit
  labels, with the selected node outlined.
- `nested-1440-collapsed.png` (regenerated after the wording fix): product first, the dashed
  active reject path, and the full terminal label visible. The Details panel sits beside the
  product figure.
- `planning-390.png`: a single column. The wide scope panel scrolls within its own container.

## Checks run

- `uv run pytest -q tests/test_native_diagrams.py tests/test_render.py tests/test_comments.py
  tests/test_diagram_backend.py`: 100 passed. This was rerun on the final tree after the wording
  and documentation changes. `-k browser` on those files: 5 passed, and the screenshots were
  regenerated.
- `uv run ruff check .`: All checks passed.
- `uv run pytest -q tests/test_installation.py tests/test_skill.py`: 10 passed.
- The full suite was not run. The contract assigns it to final acceptance.

## Limitations

- At 390px a wide child view (the planning scope view, about 596 units) scrolls horizontally inside
  its panel. Page width stays constrained.
- On desktop the sticky Details panel lines up with the product figure, not the top of the page,
  because of the grid row span. This is functional but adds whitespace beside the summary.
- `interactive_svg` and `render_html` cyclomatic complexity rose (pi-lens advisory; Ruff does not
  select C90).
- pi-lens reports cascade errors in other plans' attempt `pre-flat/` snapshots
  (supervised-execution-repair-1/-2). Those are protected paths outside this node, so they were
  left untouched.
- CSS was not checked by a CSS linter (pi-lens tool unavailable). Behaviour is covered by the
  browser tests.

## Interface handed to the next node

- DOM: `#graphs` (product) and `#process-detail` (secondary). Views are `[data-view=<slug>]` with
  id `view-<slug>`: a root `div.view-root` or a nested `details.view-child`. SVGs are
  `svg.process[data-figure=<key>]` with id `svg-<slug>`. Canonical nodes are `#node-<id>`
  (overview: `#overview-node-<id>`). Synthetic elements carry `[data-synthetic][data-display-only]`.
  Subprocess links are `[data-view-link=<slug>]`.
- Data: `#momotron-graph` has `views[]` (View.to_json) and `diagram_sources[<slug>|overview]`.
- Evidence directory: `test-artifacts/render-views/` (gitignored), copied here.
