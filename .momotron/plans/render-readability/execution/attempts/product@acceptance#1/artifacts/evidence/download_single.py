"""Fresh page per view key: does clicking its Download button produce a file?
Usage: uv run python download_single.py <html> <key> [<key> ...]"""

import json
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

with sync_playwright() as pw:
    try:
        br = pw.chromium.launch(headless=True)
    except Exception:  # noqa: BLE001 - same fallback as tests/conftest.py
        br = pw.chromium.launch(headless=True, channel="chrome")
    out = {}
    for key in sys.argv[2:]:
        page = br.new_context(accept_downloads=True).new_page()
        page.goto(Path(sys.argv[1]).resolve().as_uri())
        page.evaluate("() => document.querySelectorAll('details').forEach(d => d.open = true)")
        embedded = page.evaluate(
            "(k) => { const d = JSON.parse(document.getElementById('momotron-graph').textContent); const s = (d.diagram_sources || {})[k]; return s ? [s.kind, s.source.length] : null; }",
            key,
        )
        try:
            with page.expect_download(timeout=5000) as dl:
                page.click(f'[data-diagram-source="{key}"]')
            got = dl.value.suggested_filename
        except Exception as exc:  # noqa: BLE001
            got = "NONE: " + str(exc).splitlines()[0]
        out[key] = {"embedded": embedded, "download": got}
        page.context.close()
    br.close()
print(json.dumps(out, indent=1))
