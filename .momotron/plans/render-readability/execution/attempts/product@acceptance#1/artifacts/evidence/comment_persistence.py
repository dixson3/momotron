"""Comments saved through the served UI survive a rerender (read-only on everything except the
copy's plan.html, which is the served file).

Usage: uv run python comment_persistence.py <bundle-copy>   (from the repository root)
1. Hash every bundle file except plan.html.
2. Start the loopback review server in-process; in Chromium open a nested child view by its
   collapsed subprocess shape, select a canonical node inside it, save a comment via the form.
3. Rerender with render.render(bundle) (the CLI path), then reload the file:// page offline and
   check the comment is listed for that node and nothing is orphaned.
4. Re-hash: only plan.html may differ.
"""

import hashlib
import json
import sys
from pathlib import Path

sys.path.insert(0, "skills/momotron/scripts")
from momotron_lib import render as rmod  # noqa: E402
from momotron_lib import serve as smod  # noqa: E402
from momotron_lib.bundle import Bundle  # noqa: E402
from playwright.sync_api import sync_playwright  # noqa: E402


def hashes(root: Path) -> dict:
    return {
        str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(root.rglob("*"))
        if p.is_file() and p.name != "plan.html"
    }


def main(path: str) -> None:
    b = Bundle(path)
    before = hashes(b.path)
    out: dict = {}
    server, _thread = smod.start(b)
    try:
        with sync_playwright() as pw:
            try:
                br = pw.chromium.launch(headless=True)
            except Exception:  # noqa: BLE001 - same fallback as tests/conftest.py
                br = pw.chromium.launch(headless=True, channel="chrome")
            page = br.new_page(viewport={"width": 1440, "height": 1000})
            external = []
            page.route(
                "**/*",
                lambda r: (
                    r.continue_()
                    if r.request.url.startswith((server.url.rstrip("/"), "data:", "blob:"))
                    else (external.append(r.request.url), r.abort())
                ),
            )
            page.goto(server.url)
            slug = page.get_attribute("details.view", "data-view")
            page.click(f'[data-synthetic="subprocess"][data-view-link="{slug}"]')
            target = page.evaluate(
                "(s) => [...document.getElementById('view-' + s).querySelectorAll('[id^=\"node-\"][data-node-id]')]"
                ".filter(n => n.closest('[data-view]').dataset.view === s)[1].dataset.nodeId",
                slug,
            )
            page.click(f'[id="node-{target}"]')
            out["selected"] = page.text_content("#comment-target")
            page.fill("#comment-author", "acceptance")
            page.fill("#comment-text", "acceptance: nested-node comment")
            page.click("#comment-form [type=submit]")
            page.wait_for_function(
                "() => /Saved to disk/.test(document.getElementById('comment-status').textContent)"
            )
            out["status"] = page.text_content("#comment-status")
            out["served_external_requests"] = external
            br.close()
    finally:
        server.shutdown()
        server.server_close()
    saved = rmod.extract_comments((b.path / "plan.html").read_text())
    out["saved_on_disk"] = saved
    out["rerender"] = rmod.render(b)
    after_doc = rmod.extract_comments((b.path / "plan.html").read_text())
    out["after_rerender"] = after_doc
    with sync_playwright() as pw:
        try:
            br = pw.chromium.launch(headless=True)
        except Exception:  # noqa: BLE001
            br = pw.chromium.launch(headless=True, channel="chrome")
        page = br.new_page(viewport={"width": 1440, "height": 1000})
        ext = []
        page.route(
            "**/*",
            lambda r: (
                r.continue_()
                if r.request.url.startswith(("file:", "data:", "blob:"))
                else (ext.append(r.request.url), r.abort())
            ),
        )
        page.goto((b.path / "plan.html").as_uri())
        page.evaluate(
            "(id) => document.getElementById('node-' + id).dispatchEvent(new MouseEvent('click', {bubbles: true}))",
            out["selected"],
        )
        out["file_mode_comment_list"] = page.text_content("#comment-list")
        out["file_mode_hidden_node_revealed"] = page.evaluate(
            "(id) => { for (let p = document.getElementById('node-' + id); p; p = p.parentElement)"
            " if (p.tagName === 'DETAILS' && !p.open) return false; return true; }",
            out["selected"],
        )
        out["file_external_requests"] = ext
        br.close()
    after = hashes(b.path)
    out["non_html_bundle_files_unchanged"] = before == after
    out["changed"] = sorted(k for k in set(before) | set(after) if before.get(k) != after.get(k))
    print(json.dumps(out, indent=1, default=str))


if __name__ == "__main__":
    main(sys.argv[1])
