"""Loopback review server: each comment Save is persisted into plan.html on disk (REQ-MOMO-010).

Security model: bind 127.0.0.1 only; a random per-launch token (never written to disk) is
injected into the served page; POST requires the token, a matching ``Origin`` and ``Host``
(DNS-rebinding defence), JSON under 64 KiB, and the current comments revision. The only
writable file is the bundle's ``plan.html``; it is replaced atomically and the response is
sent only after the replace (and fsync) returned.
"""

from __future__ import annotations

import datetime as _dt
import hashlib
import hmac
import json
import os
import re
import secrets
import threading
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .errors import MomoError
from .ledger import atomic_write, now
from .render import COMMENTS_RE, extract_comments, page_lock, replace_comments

MAX_BODY = 64 * 1024
COMMENT_ID = re.compile(r"^[A-Za-z0-9._-]{1,128}$")
TYPES = {
    ".html": "text/html; charset=utf-8",
    ".md": "text/markdown; charset=utf-8",
    ".yaml": "text/plain; charset=utf-8",
    ".json": "application/json",
    ".txt": "text/plain; charset=utf-8",
    ".py": "text/plain; charset=utf-8",
    ".png": "image/png",
    ".svg": "image/svg+xml",
    ".css": "text/css",
}


class ReviewServer(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 128  # socketserver's default of 5 resets bursts of concurrent reviewers

    def __init__(self, plan: Path, port: int = 0, *, render_page: Callable[[], object] | None = None):
        self.root = plan.resolve()
        self.html_path = self.root / "plan.html"
        if self.html_path.is_symlink():
            raise MomoError("path-escape", "plan.html must be a regular file inside the bundle")
        if render_page is not None:
            # Upgrade older graph renders that did not expose comments.
            if not self.html_path.is_file() or not COMMENTS_RE.search(
                self.html_path.read_text(encoding="utf-8")
            ):
                render_page()
        elif not self.html_path.is_file():
            raise MomoError("no-html", "plan.html does not exist; run `momotron render`")
        self.token = secrets.token_urlsafe(32)
        super().__init__(("127.0.0.1", port), Handler)
        self.port = self.server_address[1]
        self.allowed_hosts = {f"127.0.0.1:{self.port}", f"localhost:{self.port}"}
        self.allowed_origins = {f"http://{h}" for h in self.allowed_hosts}

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}/"

    def save_comment(self, revision: int, comment: dict) -> tuple[int, dict]:
        """Atomically add one comment. Returns (http status, body)."""
        try:
            with page_lock(self.html_path):
                if not os.access(self.html_path, os.W_OK):
                    return 403, {"error": "plan.html is read-only on disk; the comment was NOT saved"}
                text = self.html_path.read_text(encoding="utf-8")
                doc = extract_comments(text)
                for saved in doc["comments"]:
                    if saved["id"] != comment["id"]:
                        continue
                    if all(saved.get(key) == comment[key] for key in ("target", "author", "text")):
                        return 200, {"comments": doc, "idempotent": True}
                    return 409, {"error": "comment ID already exists with different content"}
                if revision != doc["revision"]:
                    return 409, {"error": "stale revision", "revision": doc["revision"], "comments": doc}
                doc["revision"] += 1
                doc["comments"].append(dict(comment, created_at=now()))
                new_text = replace_comments(text, doc)
                atomic_write(self.html_path, new_text.encode("utf-8"))
                return 200, {"comments": doc}
        except OSError as e:
            return 500, {"error": f"disk write failed; the comment was NOT saved: {e}"}
        except MomoError as e:
            return 500, {"error": f"the comment was NOT saved: {e.message}"}


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    @property
    def review_server(self) -> ReviewServer:
        if not isinstance(self.server, ReviewServer):
            raise TypeError("review handler requires a ReviewServer")
        return self.server

    def log_message(self, format, *args):  # quiet; signature follows BaseHTTPRequestHandler
        pass

    def _send(self, status: int, body: bytes, ctype: str, extra: dict | None = None):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _json(self, status: int, data: dict):
        self._send(status, json.dumps(data).encode(), "application/json")

    def _host_ok(self) -> bool:
        return self.headers.get("Host", "") in self.review_server.allowed_hosts

    def do_GET(self):  # noqa: N802
        if not self._host_ok():
            return self._json(403, {"error": "bad Host header"})
        path = self.path.split("?", 1)[0]
        if path in ("/", "/plan.html"):
            text = self.review_server.html_path.read_text(encoding="utf-8")
            meta = f'<meta name="momotron-token" content="{self.review_server.token}">'
            text = text.replace("<head>", "<head>\n" + meta, 1)
            return self._send(
                200,
                text.encode("utf-8"),
                TYPES[".html"],
                {
                    "Content-Security-Policy": "default-src 'self'; script-src 'unsafe-inline'; "
                    "style-src 'unsafe-inline'; img-src 'self' data:; connect-src 'self'"
                },
            )
        rel = Path(path.lstrip("/"))
        if ".." in rel.parts or not path.strip("/"):
            return self._json(404, {"error": "not found"})
        root = self.review_server.root
        target = root / rel
        try:
            resolved = target.resolve(strict=True)
        except (FileNotFoundError, RuntimeError):
            return self._json(404, {"error": "not found"})
        if root not in resolved.parents or not resolved.is_file() or "execution" == rel.parts[0]:
            return self._json(404, {"error": "not found"})
        return self._send(200, resolved.read_bytes(), TYPES.get(resolved.suffix, "application/octet-stream"))

    def do_POST(self):  # noqa: N802
        if self.path != "/api/comments":
            return self._json(404, {"error": "not found"})
        if not self._host_ok():
            return self._json(403, {"error": "bad Host header"})
        if self.headers.get("Origin") not in self.review_server.allowed_origins:
            return self._json(403, {"error": "cross-origin request refused"})
        if not hmac.compare_digest(self.headers.get("X-Momotron-Token", ""), self.review_server.token):
            return self._json(403, {"error": "missing or invalid token"})
        try:
            length = int(self.headers.get("Content-Length", "-1"))
        except ValueError:
            length = -1
        if length < 0:
            return self._json(411, {"error": "Content-Length required"})
        if length > MAX_BODY:
            return self._json(413, {"error": f"body exceeds {MAX_BODY} bytes"})
        if not self.headers.get("Content-Type", "").startswith("application/json"):
            return self._json(415, {"error": "expected application/json"})
        try:
            body = json.loads(self.rfile.read(length))
            revision, comment = body["revision"], body["comment"]
            clean = {
                "id": comment["id"],
                "target": comment["target"],
                "author": comment["author"].strip(),
                "text": comment["text"],
            }
        except (json.JSONDecodeError, KeyError, TypeError, AttributeError):
            return self._json(400, {"error": "malformed comment request"})
        if (
            not isinstance(revision, int)
            or not isinstance(clean["id"], str)
            or not COMMENT_ID.match(clean["id"])
            or not isinstance(clean["target"], str)
            or not 0 < len(clean["target"]) <= 200
            or not 0 < len(clean["author"]) <= 80
            or not isinstance(clean["text"], str)
            or not 0 < len(clean["text"]) <= 8000
        ):
            return self._json(400, {"error": "invalid comment fields"})
        status, data = self.review_server.save_comment(revision, clean)
        return self._json(status, data)


def start(
    plan: Path, port: int = 0, *, render_page: Callable[[], object] | None = None
) -> tuple[ReviewServer, threading.Thread]:
    srv = ReviewServer(plan, port, render_page=render_page)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    return srv, t


def import_feedback(root: Path) -> dict:
    """Snapshot embedded comments and their rendered provenance into reviews/."""
    html_path = root / "plan.html"
    if not html_path.is_file():
        raise MomoError("no-html", "plan.html does not exist; run `momotron render`")
    raw = html_path.read_bytes()
    text = raw.decode("utf-8")
    doc = extract_comments(text)
    digest = hashlib.sha256(raw).hexdigest()
    rendered_revision = re.search(r'<meta name="momotron-revision" content="([0-9a-f]{64})">', text)
    stamp = _dt.datetime.now(_dt.UTC).strftime("%Y%m%dT%H%M%SZ")
    base = root / "reviews" / f"feedback-{stamp}-{secrets.token_hex(16)}"
    snap = {
        "type": "Feedback",
        "okf_spec": "MOMOTRON-PLAN",
        "html": "plan.html",
        "html_sha256": digest,
        "comments_revision": doc["revision"],
        "definition_digest": rendered_revision[1] if rendered_revision else None,
        "comment_ids": [c["id"] for c in doc["comments"]],
        "comments": doc["comments"],
        "imported_at": now(),
    }
    atomic_write(base.with_suffix(".json"), (json.dumps(snap, indent=1) + "\n").encode())
    atomic_write(base.with_suffix(".md"), feedback_markdown(base, digest, doc))
    return {
        "snapshot": str(base.with_suffix(".json").relative_to(root)),
        "comments": len(doc["comments"]),
        "html_sha256": digest,
    }


def feedback_markdown(base: Path, digest: str, doc: dict) -> bytes:
    """Render the same review for import and read-only provenance checks."""
    lines = [
        "---",
        "type: Review",
        "okf_spec: MOMOTRON-PLAN",
        f"description: HTML feedback snapshot of plan.html at sha256 {digest[:12]}.",
        "---",
        "# Imported HTML feedback",
        "",
        f"Snapshot of `plan.html` (sha256 `{digest}`), comments revision "
        f"{doc['revision']}. Machine copy: `{base.with_suffix('.json').name}`.",
        "",
    ]
    for c in doc["comments"]:
        body = c["text"].replace("\n", "\n  > ")
        lines.append(f"- `{c['id']}` on `{c['target']}` by {c['author']}:\n  > {body}")
    return ("\n".join(lines) + "\n").encode()
