# Plan diagram rendering

Momotron renders a top-to-bottom Mermaid flowchart for top-level plan dependencies and real BPMN
2.0 diagrams for the planning, revision, review and product graphs. Each process instance
(including each repeated use of one process) gets its own bounded, vertical view; BPMN source
includes Diagram Interchange (DI) coordinates derived from deterministic graph layering. The plan's YAML, graph
and ledger remain the execution authority: these are non-executable documentation projections,
not a BPMN import/export execution engine.

## Set up the build machine

Use the CLI inside this installed skill:

```bash
uv run <skill-dir>/scripts/momotron.py diagrams status
uv run <skill-dir>/scripts/momotron.py diagrams setup
uv run <skill-dir>/scripts/momotron.py render <plan>
```

`setup --browser chrome` requires installed Chrome; `--browser chromium` selects Playwright
Chromium. The default prefers installed Chrome and otherwise reuses/provisions Chromium.
Setup reuses exact compatible global npm packages before installing missing packages into a
private cache. It does not modify the global packages. Tested versions are **bpmn-js 18.31.1**,
**Mermaid 12.3.0** and **Playwright 1.58.0**. Setup also provisions the Python script environment.
Node/npm and network access are needed when setup must download missing packages. Planning and
execution do not require these optional rendering dependencies.

The default renderer cache is under `$XDG_CACHE_HOME/momotron/diagrams` or
`~/.cache/momotron/diagrams`. `MOMOTRON_DIAGRAM_CACHE` overrides that base directory. It contains
renderer selection, private dependencies if needed and disposable SVG entries. No execution
state or approval lives there. Rerun setup after moving/removing Node installations or browsers.

`render` uses only provisioned local dependencies, with browser network access blocked. It never
runs a project's scripts, installs packages or silently falls back to hand-drawn approximations.
If setup or native identity mapping fails, the existing HTML and its comments are preserved.

## Review the output

The exported HTML contains inline SVG, styling, interaction code, graph metadata, diagram sources
and comments. It needs no installed renderer or network connection to open. Nodes are keyboard
focusable and retain stable Momotron IDs; both the Mermaid overview and BPMN nodes open the same
details/comment panel. Process overview nodes summarize their expanded child states.

The page shows the product overview and product workflow first, then a secondary "Planning,
revision and review detail" section. In each view a child process instance is a collapsed
subprocess shape carrying its aggregate status; activating it (click, Enter or Space) opens the
child's nested panel, which shows the instance's own entry and completion events with contextual
labels. A **Views** list links every panel; links and node activation open any collapsed
ancestor panels before focusing. Canonical nodes keep `id="node-<id>"` (each appears in exactly
one view); renderer IDs are namespaced per view.

Each view provides a **Download Mermaid** or **Download BPMN** button for its exact source. A
human gate is a BPMN user task. When it has two or more displayed exits it is followed by a
display-only exclusive gateway; a single-path decision gets none. A declared outcome without an
executable successor ends in a dashed, display-only terminal whose wording states the result
(for example "Rejected — planning round stops; operator action required"). Planning roots carry
a note that a revision request starts another round only while the revision budget remains;
a standalone review's revise branch records the request and ends the review. Helper shapes are
marked `data-synthetic`/`data-display-only`, are not clickable, and are never executable
nodes, ledger entries or comment targets. Canonical node/edge annotations preserve Momotron topology;
selected-path joins and bounded revision rounds keep their Momotron semantics. bpmn.io
attribution remains visible in the BPMN export.

`serve` supplies the existing local comment-save API. A `file://` view remains read-only.
The diagram conversion does not change approvals, worker results, state transitions or comment
conflict handling. Diagram source downloads describe the captured snapshot, not a live editor.

## Implementation and provenance

The self-contained backend in `scripts/momotron_lib/diagram_backend.py` is adapted from James
Dixson's MIT-licensed slidetool renderer. Momotron does not import a slidetool checkout or need
the slidetool skill installed. `diagram_sources.py` builds the overview and compatible flat BPMN; `diagram_views.py` derives
the per-instance view hierarchy; `diagrams.py` validates,
caches, namespaces and annotates the native SVG. Renderer package notices remain with their
installed dependencies. Inline SVG rejects active elements, external resource references and
untrusted handlers; node interactions come from Momotron's own script.
