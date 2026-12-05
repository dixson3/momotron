"""file:// page opened at #node-<id> for a node inside a collapsed nested panel: is it revealed,
focused and selected? Usage: uv run python hash_reveal.py <html> <node-id> [<node-id> ...]"""

import json
import sys
from pathlib import Path
from urllib.parse import quote

from playwright.sync_api import sync_playwright

with sync_playwright() as pw:
    try:
        br = pw.chromium.launch(headless=True)
    except Exception:  # noqa: BLE001 - same fallback as tests/conftest.py
        br = pw.chromium.launch(headless=True, channel="chrome")
    out = {}
    for nid in sys.argv[2:]:
        page = br.new_page(viewport={"width": 1440, "height": 1000})
        page.route(
            "**/*",
            lambda r: r.continue_() if r.request.url.startswith(("file:", "data:", "blob:")) else r.abort(),
        )
        page.goto(Path(sys.argv[1]).resolve().as_uri() + "#node-" + quote(nid, safe=""))
        page.wait_for_timeout(300)
        out[nid] = page.evaluate(
            """(id) => { const n = document.getElementById('node-' + id); let open = true;
          for (let p = n; p; p = p.parentElement) if (p.tagName === 'DETAILS' && !p.open) open = false;
          return {revealed: open, focused: document.activeElement === n,
                  comment_target: document.getElementById('comment-target').textContent,
                  comments: document.getElementById('comment-list').textContent}; }""",
            nid,
        )
        page.close()
    br.close()
print(json.dumps(out, indent=1))
