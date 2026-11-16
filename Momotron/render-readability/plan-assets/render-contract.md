# Renderer contract for issue 1

This plan changes presentation only. The authoritative request and issue are in `references/`.

## 1. Hierarchy

`graph.py` deliberately expands subprocesses for execution. Keep that graph intact. In `diagram_sources.py` (and a small presentation module if warranted), derive a view hierarchy using canonical instance IDs, node `source`/`process`/`root` metadata and frozen definitions. Repeated uses of the same process are distinct instances. Do not infer identity solely from process type or title. Use named parent summaries with collapsed subprocess shapes linked to separate/expandable detail panels; each detail view needs clear entry and completion. Internal start/end nodes keep their canonical identity and become visible in their own process view, not a misleading sequence of top-level starts and ends. Existing `render_svg` callers need a compatible path while integration lands.

## 2. Layout and view ordering

Change the Mermaid product overview to `flowchart TB`. Use vertical native BPMN geometry for bounded process views. Put product dependencies and product execution before planning/revision/review detail. Merely rotating the existing flat graph is insufficient. Browser acceptance must inspect the default nested planning workflow and a repeated-subprocess fixture. At a 1440px desktop viewport the default workflow's hierarchy should be intelligible without traversing a 4000px horizontal strip; native SVG/viewBox dimensions and panel screenshots are evidence. On mobile, constrain the document width and allow local scrolling where genuinely necessary. Do not obtain apparent readability by scaling text to illegibility. Branch labels and paths must not overlap task text or intercept node clicks.

## 3. Decisions and completions

Display all declared outcomes of gateways and human gates. A declared outcome without an executable successor gets a display-only terminal path with accurate wording, such as `Rejected — operator action required`. Do not add anything to the execution graph or ledger. Distinguish actual continuation edges from synthetic explanatory edges in projection metadata and SVG annotation. Routing diamonds are based on multiple displayed outcome paths, not `Graph.is_branching()`. Keep canonical human gates as user tasks. A gate with one real continuation and a displayed reject termination can have a two-exit helper; a genuinely single-path decision must not get a gratuitous diamond. Give child process exits, review completion, approval and implementation completion contextual labels.

A standalone review's revise branch records the request and ends that review. For a planning-bound review, `planning._advance()` may start a separate revision round if its existing budget allows it. Show this distinction accurately; do not claim all revision rounds need fresh authorization, invent an automatic edit loop inside the review, or change the current policy. Review rejection does not silently restart planning. Exhausted budgets and operator actions remain explicit.

## 4. HTML and interactions

Integrate the view hierarchy into `render.py`, `diagrams.py`, `assets/render.js` and `assets/render.css`. Preserve original canonical IDs for details, ledger state, selected edges and comment targets, even when the same entity appears in a summary and detail view. Namespace actual DOM IDs across figures. Synthetic containers/terminals must never masquerade as real execution nodes or valid ledger/comment targets. Use keyboard-accessible expansion/navigation and reveal the relevant panel before focusing a hidden node. Preserve stored comments and orphan handling on rerender. Export the exact Mermaid/BPMN source for each displayed view; sources remain valid non-executable diagrams. Retain bpmn.io attribution and dependency pins.

## 5. Boundaries

Do not modify runner readiness, `Graph.is_branching()`, review outcomes, planning revision authorization/budgets, candidate publication, approval, or ledger semantics. Do not hand-edit frozen definitions, execution state, other attempts, or installed skill copies. Renderer inputs are read-only, rendering never runs project scripts, and normal rendering never downloads dependencies. Preserve hostile-label and SVG security protections. New presentation metadata may be derived from existing graph data; a change to execution code needs explicit escalation, not a convenient shortcut.

## 6. Acceptance and documentation

Add direct regressions for nested and repeated process instances, all gate outcomes, single/multi-path routing, contextual exit labels, and standalone versus planning-bound revision explanations. Real-browser checks must exercise visible labels, panel expansion, mouse/keyboard selection, status overlays, comments across rerenders, native source downloads and offline loading. Snapshot definition/approval/state bytes around rendering to prove no mutation. Extend existing test infrastructure; do not build a custom acceptance framework. Use the full suite and Ruff once at final acceptance, rerunning only when changes or failures warrant it. Inspect screenshots as well as DOM assertions. Record actual commands, results, tested cases and limitations in artifacts.

Update `skills/momotron/SKILL.md`, `skills/momotron/references/diagrams.md`, `README.md`, `SPEC.md` and `docs/architecture.md` only where the final behavior changes. No essay or new narrative deliverable is required.

## 7. Sessions and authority

Workers and the decision controller use acpx Pi sessions with the advertised model ID `magpie/claude/claude-opus-5-5`. Each worker has a fresh attempt-scoped session; final acceptance is independent. Controller proposals are applied only through Momotron's validator. The controller may accept/retry/block/fail worker results; it never resolves human gates. Review findings are BLOCKING, NONBLOCKING or DEFERRED; block for demonstrated acceptance failures, not extra evidence machinery. Scope excludes deployment, live trials, GitHub writes and application commits/pushes. Primary-side plan bookkeeping is committed as it changes.
