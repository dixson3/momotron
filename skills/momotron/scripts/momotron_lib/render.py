"""HTML review assets and atomic publication for graph plans."""

from __future__ import annotations

import fcntl
import hashlib
import html
import json
import os
import re
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from . import skill_root
from .errors import MomoError
from .ledger import atomic_write

COMMENTS_ID = "momotron-comments"
COMMENTS_RE = re.compile(r'<script type="application/json" id="momotron-comments">(.*?)</script>', re.S)
GRAPH_RE = re.compile(r'<script type="application/json" id="momotron-graph">(.*?)</script>', re.S)


def e(text) -> str:
    return html.escape("" if text is None else str(text), quote=True)


def json_block(data) -> str:
    """Encode JSON for an inline script element."""
    return (
        json.dumps(data, ensure_ascii=False, sort_keys=True)
        .replace("&", "\\u0026")
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("\u2028", "\\u2028")
        .replace("\u2029", "\\u2029")
    )


def extract_comments(text: str) -> dict:
    match = COMMENTS_RE.search(text)
    if not match:
        return {"revision": 0, "comments": []}
    try:
        doc = json.loads(match[1])
    except json.JSONDecodeError as exc:
        raise MomoError("comments-invalid", "embedded comments block is not valid JSON") from exc
    if not isinstance(doc, dict) or not isinstance(doc.get("comments"), list):
        raise MomoError("comments-invalid", "embedded comments block is malformed")
    return doc


def replace_comments(text: str, doc: dict) -> str:
    block = f'<script type="application/json" id="{COMMENTS_ID}">{json_block(doc)}</script>'
    text, count = COMMENTS_RE.subn(lambda _: block, text, count=1)
    if count != 1:
        raise MomoError("comments-invalid", "no comments block in the HTML file")
    return text


@contextmanager
def page_lock(target: Path) -> Iterator[None]:
    """Lock a stable file while the review page is replaced."""
    lock = target.parent.resolve() / f".{target.name}.lock"
    lock.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(lock, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        if target.is_symlink():
            raise MomoError("path-escape", f"{target.name} must be a regular file")
        yield
    finally:
        os.close(fd)


def publish_page(target: Path, text: str) -> dict:
    """Merge current comments immediately before publishing a rendered page."""
    graph = GRAPH_RE.search(text)
    if graph is None:
        raise MomoError("render-invalid", "rendered page has no review target data")
    try:
        node_ids = json.loads(graph[1])["nodes"].keys()
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        raise MomoError("render-invalid", "rendered page has malformed review target data") from exc
    with page_lock(target):
        previous = target.read_text(encoding="utf-8") if target.is_file() else ""
        doc = extract_comments(previous)
        for comment in doc["comments"]:
            comment["orphaned"] = comment.get("target") not in node_ids
        data = replace_comments(text, doc).encode("utf-8")
        atomic_write(target, data)
    return {
        "html": str(target),
        "sha256": hashlib.sha256(data).hexdigest(),
        "comments": len(doc["comments"]),
        "orphaned": sum(1 for comment in doc["comments"] if comment["orphaned"]),
    }


def _asset(name: str) -> str:
    return (skill_root() / "assets" / name).read_text(encoding="utf-8")


def review_styles() -> str:
    return f"<style>{_asset('render.css')}</style>"


def review_notice(plan_id: str) -> str:
    return f"""<p id="save-mode" class="notice" role="status">Opened as a file: this page is a read-only review artifact.
Saving comments requires <code>momotron serve {e(plan_id)}</code>.</p>"""


def review_panel() -> str:
    return """<aside id="details" aria-live="polite" aria-labelledby="details-h">
<h2 id="details-h">Details</h2>
<div id="details-body"><p class="muted">Select a node (click, or focus and press Enter) to see its details.</p></div>
<section id="comments" aria-labelledby="comments-h">
<h3 id="comments-h">Comments</h3>
<ul id="comment-list"></ul>
<form id="comment-form" hidden>
<label for="comment-author">Author</label><input id="comment-author" name="author" required maxlength="80">
<label for="comment-text">Comment on <span id="comment-target">plan</span></label>
<textarea id="comment-text" name="text" rows="4" required maxlength="8000"></textarea>
<button type="submit" id="comment-save">Save</button>
<p id="comment-status" role="status"></p>
</form>
</section>
<section id="orphans" aria-labelledby="orphans-h" hidden><h3 id="orphans-h">Orphaned comments</h3><ul id="orphan-list"></ul></section>
</aside>"""


def review_scripts(data: dict) -> str:
    comments = {"revision": 0, "comments": []}
    return f'''<script type="application/json" id="momotron-graph">{json_block(data)}</script>
<script type="application/json" id="{COMMENTS_ID}">{json_block(comments)}</script>
<script>{_asset("render.js")}</script>'''
