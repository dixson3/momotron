"""Loopback review server: each comment Save is persisted into plan.html on disk (REQ-MOMO-010).

Security model: bind 127.0.0.1 only; a random per-launch token (never written to disk) is
injected into the served page; POST requires the token, a matching ``Origin`` and ``Host``
(DNS-rebinding defence), JSON under 64 KiB, and the current comments revision. The only
writable file is the bundle's ``plan.html``; it is replaced atomically and the response is
sent only after the replace (and fsync) returned.
"""

from __future__ import annotations

import datetime as _dt
import fcntl
import hashlib
import hmac
import json
import os
import re
import secrets
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .bundle import Bundle
from .errors import MomoError
from .ledger import atomic_write, now
from .render import extract_comments, render, replace_comments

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

    def __init__(self, bundle: Bundle, port: int = 0):
        self.bundle = bundle
        self.html_path = bundle.path / "plan.html"
        if self.html_path.is_symlink():
            raise MomoError("path-escape", "plan.html must be a regular file inside the bundle")
        if not self.html_path.is_file():
            render(bundle)
        self.token = secrets.token_urlsafe(32)
        self.write_lock = threading.Lock()
        super().__init__(("127.0.0.1", port), Handler)
        self.port = self.server_address[1]
        self.allowed_hosts = {f"127.0.0.1:{self.port}", f"localhost:{self.port}"}
        self.allowed_origins = {f"http://{h}" for h in self.allowed_hosts}

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}/"

    def save_comment(self, revision: int, comment: dict) -> tuple[int, dict]:
        """Atomically add one comment. Returns (http status, body)."""
        with self.write_lock:
            (self.bundle.path / "execution").mkdir(exist_ok=True)
            lock_fd = os.open(self.bundle.path / "execution" / ".html.lock", os.O_RDWR | os.O_CREAT, 0o644)
            try:
                fcntl.flock(lock_fd, fcntl.LOCK_EX)
                if not os.access(self.html_path, os.W_OK):
                    return 403, {"error": "plan.html is read-only on disk; the comment was NOT saved"}
                text = self.html_path.read_text(encoding="utf-8")
                doc = extract_comments(text)
                if any(c["id"] == comment["id"] for c in doc["comments"]):
                    return 200, {"comments": doc, "idempotent": True}
                if revision != doc["revision"]:
                    return 409, {"error": "stale revision", "revision": doc["revision"], "comments": doc}
                comment = dict(comment, created_at=now())
                doc = {
                    "revision": doc["revision"] + 1,
                    "comments": [{k: v for k, v in c.items() if k != "orphaned"} for c in doc["comments"]]
                    + [comment],
                }
                new_text = replace_comments(text, doc)
                try:
                    atomic_write(self.html_path, new_text.encode("utf-8"))
                except OSError as e:
                    return 500, {"error": f"disk write failed; the comment was NOT saved: {e}"}
                return 200, {"comments": doc}
            finally:
                fcntl.flock(lock_fd, fcntl.LOCK_UN)
                os.close(lock_fd)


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
        target = self.review_server.bundle.path / rel
        try:
            resolved = target.resolve(strict=True)
        except (FileNotFoundError, RuntimeError):
            return self._json(404, {"error": "not found"})
        root = self.review_server.bundle.path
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


def start(bundle: Bundle, port: int = 0) -> tuple[ReviewServer, threading.Thread]:
    srv = ReviewServer(bundle, port)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    return srv, t


def import_feedback(bundle: Bundle) -> dict:
    """Snapshot embedded comments into reviews/ (REQ-MOMO-010.e). Never edits plan.yaml."""
    html_path = bundle.path / "plan.html"
    if not html_path.is_file():
        raise MomoError("no-html", "plan.html does not exist; run `momotron render`")
    raw = html_path.read_bytes()
    doc = extract_comments(raw.decode("utf-8"))
    digest = hashlib.sha256(raw).hexdigest()
    stamp = _dt.datetime.now(_dt.UTC).strftime("%Y%m%dT%H%M%SZ")
    base = bundle.path / "reviews" / f"feedback-{stamp}"
    snap = {
        "type": "Feedback",
        "okf_spec": "MOMOTRON-PLAN",
        "html": "plan.html",
        "html_sha256": digest,
        "comments_revision": doc["revision"],
        "definition_digest": bundle.definition_digest(),
        "comment_ids": [c["id"] for c in doc["comments"]],
        "comments": doc["comments"],
        "imported_at": now(),
    }
    atomic_write(base.with_suffix(".json"), (json.dumps(snap, indent=1) + "\n").encode())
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
    atomic_write(base.with_suffix(".md"), ("\n".join(lines) + "\n").encode())
    bundle.log(f"imported {len(doc['comments'])} HTML comment(s) into reviews/{base.name}")
    return {
        "snapshot": str(base.with_suffix(".json").relative_to(bundle.path)),
        "comments": len(doc["comments"]),
        "html_sha256": digest,
    }
