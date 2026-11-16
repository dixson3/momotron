# Plan diagram rendering

Momotron renders a Mermaid flowchart for top-level plan dependencies and real BPMN 2.0 diagrams
for expanded planning, revision, review and product graphs. BPMN source includes Diagram
Interchange (DI) coordinates derived from deterministic graph layering. The plan's YAML, graph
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

Each figure provides a **Download Mermaid** or **Download BPMN** button. A human gate is a BPMN
user task, followed by a display-only exclusive gateway when it routes outcomes. Those helper
shapes are not executable nodes. Canonical node/edge annotations preserve Momotron topology;
selected-path joins and bounded revision rounds keep their Momotron semantics. bpmn.io
attribution remains visible in the BPMN export.

`serve` supplies the existing local comment-save API. A `file://` view remains read-only.
The diagram conversion does not change approvals, worker results, state transitions or comment
conflict handling. Diagram source downloads describe the captured snapshot, not a live editor.

## Implementation and provenance

The self-contained backend in `scripts/momotron_lib/diagram_backend.py` is adapted from James
Dixson's MIT-licensed slidetool renderer. Momotron does not import a slidetool checkout or need
the slidetool skill installed. `diagram_sources.py` projects the graph; `diagrams.py` validates,
caches, namespaces and annotates the native SVG. Renderer package notices remain with their
installed dependencies. Inline SVG rejects active elements, external resource references and
untrusted handlers; node interactions come from Momotron's own script.
