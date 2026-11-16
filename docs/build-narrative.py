#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = ["jinja2>=3.1", "markdown-it-py>=3.0", "pyyaml>=6.0"]
# ///
"""Build this narrative with slidetool and cross-section footnotes.

MIT, Copyright (c) 2026 James Dixson.
Slidetool renders sections independently and has no native footnote support. This
small export adapter resolves the document's single-line notes before each section
is rendered, leaving the canonical Markdown and its embedded download unchanged.
"""

import argparse
import html
import importlib.util
import re
import sys
from pathlib import Path
from typing import Any


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--slidetool", type=Path, default=Path.home() / ".agents/skills/slidetool")
    args = parser.parse_args()
    script = args.slidetool.expanduser() / "scripts/slidetool.py"
    # Native diagram rendering imports the skill's sibling diagrams module.
    sys.path.insert(0, str(script.parent.resolve()))
    spec = importlib.util.spec_from_file_location("momotron_slidetool", script)
    if spec is None or spec.loader is None:
        parser.error(f"cannot load slidetool from {script}")
    tool: Any = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = tool
    spec.loader.exec_module(tool)

    source = Path(__file__).with_name("how-momotron-works.md")
    raw = source.read_text()
    definition = re.compile(r"^\[\^([\w-]+)\]: (.+)$", re.MULTILINE)
    notes = dict(definition.findall(raw))
    marker = re.compile(r"\[\^([\w-]+)\]")
    references = marker.findall(definition.sub("", raw))
    missing = set(references) - notes.keys()
    if missing:
        parser.error(f"unresolved notes: {sorted(missing)}")
    numbers = {key: i + 1 for i, key in enumerate(dict.fromkeys(references))}
    render = tool.render_narrative_md

    def render_with_notes(text):
        def note(match):
            key, body = match.groups()
            safe = html.escape(key, quote=True)
            return f'<p id="note-{safe}"><strong>[{numbers[key]}]</strong> {tool._inline.render(body)}</p>'

        def reference(match):
            key = match.group(1)
            safe = html.escape(key, quote=True)
            return f'<sup><a href="#note-{safe}" aria-label="Source note {numbers[key]}">[{numbers[key]}]</a></sup>'

        return render(marker.sub(reference, definition.sub(note, text)))

    tool.render_narrative_md = render_with_notes
    output = source.with_suffix(".html")
    tool.build_narrative(source, output, None, [], None, True)
    print(f"Built {output.name}: {len(notes)} notes, {len(references)} linked citations")


if __name__ == "__main__":
    main()
