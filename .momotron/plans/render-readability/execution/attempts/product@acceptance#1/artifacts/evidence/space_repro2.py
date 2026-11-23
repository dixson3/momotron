"""Space on a collapsed subprocess shape, first action on a fresh page, with event tracing.

Usage: uv run python space_repro2.py <html>
For each key in (Space, Enter) on a fresh page: focus the shape linked to the first child
view, record activeElement, keydown events reaching the shape, toggles, and the open state.
"""

import json
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

TRACE = """(sel) => { window.__k = []; window.__t = [];
  const s = document.querySelector(sel);
  s.addEventListener('keydown', e => window.__k.push(['shape', e.key, e.defaultPrevented]), true);
  document.addEventListener('keydown', e => window.__k.push(['doc', e.key, e.defaultPrevented, e.target.tagName]));
  document.querySelectorAll('details').forEach(d => d.addEventListener('toggle', () => window.__t.push([d.id, d.open]))); }"""


def main(html: str) -> None:
    out = {}
    with sync_playwright() as pw:
        try:
            br = pw.chromium.launch(headless=True)
        except Exception:  # noqa: BLE001 - same fallback as tests/conftest.py
            br = pw.chromium.launch(headless=True, channel="chrome")
        for key in ("Space", "Enter"):
            page = br.new_page(viewport={"width": 1440, "height": 1000})
            page.route(
                "**/*",
                lambda r: (
                    r.continue_() if r.request.url.startswith(("file:", "data:", "blob:")) else r.abort()
                ),
            )
            page.goto(Path(html).resolve().as_uri())
            slug = page.get_attribute("details.view", "data-view")
            sel = f'[data-synthetic="subprocess"][data-view-link="{slug}"]'
            page.evaluate(TRACE, sel)
            page.focus(sel)
            active = page.evaluate("(sel) => document.activeElement === document.querySelector(sel)", sel)
            page.keyboard.press(key)
            page.wait_for_timeout(300)
            out[key] = {
                "view": slug,
                "focused_shape": active,
                "open": page.evaluate(f"() => document.getElementById('view-{slug}').open"),
                "keydowns": page.evaluate("() => window.__k"),
                "toggles": page.evaluate("() => window.__t"),
            }
            page.close()
        br.close()
    print(json.dumps(out, indent=1))


if __name__ == "__main__":
    main(sys.argv[1])
