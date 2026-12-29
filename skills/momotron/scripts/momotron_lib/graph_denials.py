"""Fixed vocabulary for denied graph writes. No caller arguments or error text enter the record."""

import contextlib
import contextvars
import json
import os
import re
import stat

from .errors import MomoError

FILE = "sessions/write-denials.jsonl"
LIMIT = 64
MAX_LINE = 768
_verified = contextvars.ContextVar("verified_turn", default=None)


def verified(prompt):
    _verified.set(prompt["prompt_id"])


@contextlib.contextmanager
def capture(run, operation):
    token = _verified.set(None)
    try:
        yield
    except MomoError as exc:
        if exc.code in {
            "controller-unauthorized",
            "controller-fenced",
            "controller-busy",
            "controller-conflict",
            "result-conflict",
            "pim-result-conflict",
            "stale-attempt",
            "unknown-attempt",
            "unknown-owner",
            "owner-not-ready",
            "invalid-attempt",
            "okf-foreground-only",
            "worker-timeout",
            "controller-mode",
        } or (exc.code == "usage" and operation == "dispatch"):
            record(run, operation, exc.code)
        raise
    finally:
        _verified.reset(token)


def record(run, operation, reason, *, native=None):
    # No evidence failure changes a refusal into permission or masks the original code.
    from . import graph_execute as X
    from . import graph_record as archive

    try:
        if not run.path.is_dir() or os.path.lexists(run.path / archive.RESULT_FILE):
            return
        with X.launch_guard(run), X._controller_lock(run):
            if any(os.path.lexists(run.path / name) for name in (archive.RESULT_FILE, archive.INDEX_REL)):
                return
            doc = X._controller_doc(run)
            launch = (doc.get("native") or {}).get("launch_id") or (doc.get("prompt") or {}).get("prompt_id")
            actor = "unknown"
            if native and native == launch:
                actor = "native"
            elif _verified.get() and _verified.get() == launch:
                actor = "controller"
            if not isinstance(launch, str) or not re.fullmatch(
                r"(?:prompt-[0-9]{3,9}|native-[a-f0-9]{32})", launch
            ):
                launch = None
            current = doc.get("current") or {}
            attempt = current.get("attempt") if doc.get("phase") in ("dispatch", "decided") else None
            claim = doc.get("dispatch_claim") or {}
            if not attempt and launch and claim.get("launch") == launch:
                attempt = doc.get("dispatch_attempt")
            if not isinstance(attempt, str) or not re.fullmatch("[0-9a-f]{64}", attempt):
                attempt = None
            elif (run.path / "attempts" / attempt / "ack.json").is_file():
                attempt = None
            source = os.environ.get(X.PROMPT_ROLE_ENV)
            event = dict(
                run=run.run_id,
                at=X._now(),
                actor=actor,
                claimed=source if source in ("worker", "controller", "operator") else "unknown",
                launch=launch,
                attempt=attempt,
                operation=operation,
                reason=reason,
                disposition="denied",
            )
            _append(run, event)
    except (MomoError, OSError, ValueError, KeyError, AttributeError, TypeError, RecursionError):
        return


def _append(run, event):
    from . import ledger as L

    path = run.path / FILE
    if path.parent.is_symlink() or path.parent.resolve() != run.path.resolve() / "sessions":
        return
    path.parent.mkdir(exist_ok=True)
    lines = []
    if os.path.lexists(path):
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_size > LIMIT * MAX_LINE or info.st_nlink != 1:
            return
        lines = path.read_bytes().splitlines()[-(LIMIT - 1) :]
    row = json.dumps(event, sort_keys=True, separators=(",", ":")).encode()
    if len(row) < MAX_LINE:
        L.atomic_write(path, b"\n".join([*lines, row]) + b"\n", durable=True)
