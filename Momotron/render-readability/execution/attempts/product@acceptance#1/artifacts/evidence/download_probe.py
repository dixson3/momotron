"""Click every [data-diagram-source] button with all panels open; report which produce a download.

Usage: uv run python download_probe.py <html>
"""

import json
import sys
from pathlib import Path

from playwright.sync_api import TimeoutError as PWTimeout
from playwright.sync_api import sync_playwright


def main(html: str) -> None:
    rows = []
    with sync_playwright() as pw:
        try:
            br = pw.chromium.launch(headless=True)
        except Exception:  # noqa: BLE001 - same fallback as tests/conftest.py
            br = pw.chromium.launch(headless=True, channel="chrome")
        ctx = br.new_context(viewport={"width": 1440, "height": 1000}, accept_downloads=True)
        page = ctx.new_page()
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto(Path(html).resolve().as_uri())
        page.evaluate("() => document.querySelectorAll('details').forEach(d => d.open = true)")
        keys = page.evaluate(
            "() => [...document.querySelectorAll('[data-diagram-source]')].map(b => b.dataset.diagramSource)"
        )
        have = page.evaluate(
            "() => Object.keys(JSON.parse(document.getElementById('momotron-graph').textContent).sources || {})"
        )
        for i, key in enumerate(keys):
            btn = page.query_selector_all("[data-diagram-source]")[i]
            row = {"key": key, "visible": btn.is_visible(), "in_sources": key in have}
            try:
                with page.expect_download(timeout=4000) as dl:
                    btn.click(timeout=4000)
                row["download"] = dl.value.suggested_filename
            except PWTimeout as exc:
                row["download"] = None
                row["error"] = str(exc).splitlines()[0]
            rows.append(row)
        br.close()
    print(json.dumps({"source_keys": have, "buttons": rows, "page_errors": errors}, indent=1))


if __name__ == "__main__":
    main(sys.argv[1])
