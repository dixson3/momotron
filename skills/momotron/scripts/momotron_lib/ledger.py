"""Durable artifact writes and worker result validation."""

import contextlib
import datetime as _dt
import json
import os
import tempfile
from pathlib import Path
from typing import Any

from .errors import MomoError


def now() -> str:
    return _dt.datetime.now(_dt.UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def fsync_dir(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _fsync_dir(path: Path) -> None:
    with contextlib.suppress(OSError):
        fsync_dir(path)


def atomic_write(path: Path, data: bytes, *, durable: bool = False) -> None:
    """Temp file + fsync + os.replace + parent fsync (REQ-MOMO-006.b)."""
    new_dirs = []
    if durable:
        for parent in path.parents:
            if parent.is_dir():
                break
            new_dirs.append(parent)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise
    if durable:
        fsync_dir(path.parent)
        for directory in new_dirs:
            fsync_dir(directory.parent)
    else:
        _fsync_dir(path.parent)


RESULT_KEYS = {"status", "summary", "outputs", "artifacts"}


def validate_result(doc: Any) -> dict:
    """Typed worker result (REQ-MOMO-007.c)."""
    if not isinstance(doc, dict):
        raise MomoError("result-invalid", "result must be a JSON object")
    extra = set(doc) - RESULT_KEYS
    if extra:
        raise MomoError("result-invalid", f"unknown result keys {sorted(extra)}")
    if doc.get("status") not in ("succeeded", "failed"):
        raise MomoError("result-invalid", "result.status must be 'succeeded' or 'failed'")
    if not isinstance(doc.get("summary", ""), str):
        raise MomoError("result-invalid", "result.summary must be a string")
    if not isinstance(doc.get("outputs", {}), dict):
        raise MomoError("result-invalid", "result.outputs must be an object")
    arts = doc.get("artifacts", [])
    if not isinstance(arts, list) or not all(isinstance(a, str) for a in arts):
        raise MomoError("result-invalid", "result.artifacts must be a list of strings")
    return {
        "status": doc["status"],
        "summary": doc.get("summary", ""),
        "outputs": doc.get("outputs", {}),
        "artifacts": arts,
    }


def read_result_file(path: Path) -> dict | None:
    if not path.is_file():
        return None
    try:
        return validate_result(json.loads(path.read_text(encoding="utf-8")))
    except (json.JSONDecodeError, MomoError):
        return None
