# Narrative diagrams

The [editable narrative](../how-momotron-works.md) includes [the attempt sequence](attempt-sequence.mmd). It shows the controller requesting work, PIM recording the claim, and Momotron saving the result and acknowledgement. The builder renders the Mermaid source to SVG and embeds it in the HTML.

The older `bundle-model.mmd`, `planning-lifecycle.bpmn` and `supervision-flow.bpmn` files describe the retired YAML runtime. They are historical figures from the previous edition.

## Build and check

From the repository root, using the installed slidetool skill:

```bash
SLIDETOOL="$HOME/.agents/skills/slidetool"
uv run "$SLIDETOOL/scripts/diagrams.py" setup
uv run --offline docs/build-narrative.py --slidetool "$SLIDETOOL"
uv run --offline "$SLIDETOOL/scripts/slidetool.py" check docs/how-momotron-works.html
uv run --offline "$SLIDETOOL/scripts/browser_check.py" --narrative docs/how-momotron-works.html
```

The HTML embeds the diagram, fonts, styles, interaction code and downloadable Markdown. Source links may require access to the repository.
