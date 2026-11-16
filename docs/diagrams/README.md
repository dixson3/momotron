# Native BPMN and UML narrative diagrams

`../how-momotron-works.md` is the editable narrative. It uses slidetool's native `bpmn` and
`mermaid` fences with local `src` paths. The builder renders these to embedded SVG during the
build. Readers need no diagram runtime, CDN or network connection.

| Source | Renderer | Purpose |
| :-- | :-- | :-- |
| `planning-lifecycle.bpmn` | bpmn-js | BPMN 2.0 process from scope approval to review, revision request and product authorization |
| `supervision-flow.bpmn` | bpmn-js | BPMN 2.0 process for observation and the separately invoked advice path |
| `bundle-model.mmd` | Mermaid | UML conceptual domain model; these records are not literal Python classes |
| `attempt-sequence.mmd` | Mermaid | UML sequence for claim, dispatch, submission, checks and acceptance |

The `.bpmn` files contain BPMN Diagram Interchange (DI) shape bounds, label bounds and sequence
flow waypoints. They are non-executable explanatory models. Momotron's runtime still uses its
own YAML process subset and does not import BPMN XML. Edit BPMN source in a modeler that preserves
DI, or update its coordinates directly. Slidetool renders the supplied layout without inventing one.

## Build

From the repository root:

```bash
# Point this at the updated slidetool skill.
SLIDETOOL="$HOME/.agents/skills/slidetool"
uv run "$SLIDETOOL/scripts/diagrams.py" setup
uv run docs/build-narrative.py --slidetool "$SLIDETOOL"
uv run "$SLIDETOOL/scripts/slidetool.py" check docs/how-momotron-works.html
uv run "$SLIDETOOL/scripts/browser_check.py" --narrative docs/how-momotron-works.html
```

Setup reuses installed renderer packages and Google Chrome where available, provisioning only
missing dependencies. The verified build used **bpmn-js 18.31.1**, **Mermaid 12.3.0** and installed
Google Chrome. bpmn.io attribution is preserved in the exported BPMN figures.

The small `../build-narrative.py` adapter adds cross-section footnotes to slidetool's narrative
builder. Diagram rendering uses the skill's native implementation. The canonical Markdown and
its embedded download are unchanged by the export adapter.

For a standalone figure, use the same native renderer:

```bash
uv run --offline "$SLIDETOOL/scripts/diagrams.py" render bpmn \
  docs/diagrams/planning-lifecycle.bpmn -o /tmp/planning-lifecycle.svg
uv run --offline "$SLIDETOOL/scripts/diagrams.py" render mermaid \
  docs/diagrams/bundle-model.mmd -o /tmp/bundle-model.svg
```

The HTML embeds figures, fonts, styling, interaction code and a downloadable Markdown source.
Source-reference links may require the repository or network access. Inspect label placement
and diagram semantics after edits; successful XML import does not prove a good layout.
