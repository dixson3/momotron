"""Reproduce keyboard Space on a collapsed subprocess shape (render.js data-view-link handler).

Usage: uv run python space_repro.py <html>
Logs every <details> toggle, then reports the panel's open state after Enter and after Space,
both via Playwright's keyboard.press and via separate keydown/keyup to show which event closes it.
"""

import json
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

LOG = """() => { window.__t = []; document.querySelectorAll('details').forEach(d =>
  d.addEventListener('toggle', () => window.__t.push([d.id, d.open, document.activeElement.tagName]))); }"""


def main(html: str) -> None:
    out = {}
    with sync_playwright() as pw:
        try:
            br = pw.chromium.launch(headless=True)
        except Exception:  # noqa: BLE001 - same fallback as tests/conftest.py
            br = pw.chromium.launch(headless=True, channel="chrome")
        out["browser"] = br.version
        page = br.new_page(viewport={"width": 1440, "height": 1000})
        page.route(
            "**/*",
            lambda r: r.continue_() if r.request.url.startswith(("file:", "data:", "blob:")) else r.abort(),
        )
        page.goto(Path(html).resolve().as_uri())
        slug = page.get_attribute("details.view", "data-view")
        sel = f'[data-synthetic="subprocess"][data-view-link="{slug}"]'
        for key in ("Enter", " ", "Space"):
            page.evaluate(f"() => document.getElementById('view-{slug}').open = false")
            page.wait_for_timeout(100)
            page.evaluate(LOG)
            page.focus(sel)
            page.keyboard.press(key)
            page.wait_for_timeout(300)
            out[repr(key)] = {
                "open": page.evaluate(f"() => document.getElementById('view-{slug}').open"),
                "toggles": page.evaluate("() => window.__t"),
            }
        page.evaluate(f"() => document.getElementById('view-{slug}').open = false")
        page.wait_for_timeout(100)
        page.evaluate(LOG)
        page.focus(sel)
        page.keyboard.down("Space")
        page.wait_for_timeout(150)
        out["space_after_keydown"] = page.evaluate(f"() => document.getElementById('view-{slug}').open")
        page.keyboard.up("Space")
        page.wait_for_timeout(300)
        out["space_after_keyup"] = page.evaluate(f"() => document.getElementById('view-{slug}').open")
        out["space_split_toggles"] = page.evaluate("() => window.__t")
        out["view"] = slug
        br.close()
    print(json.dumps(out, indent=1))


if __name__ == "__main__":
    main(sys.argv[1])
