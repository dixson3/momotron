# Copyright (c) 2026 James Dixson (dixson3). MIT License.
"""Write-ahead records for publication rewrites and their digest checks."""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from pathlib import Path

from . import graph_layout as G
from . import graph_paths as paths
from . import ledger as L

STAGE = ".publish-rewrites.tmp"
INDEX = "artifacts/index.json"


def _read(path: Path) -> dict:
    return json.loads(path.read_bytes()) if path.is_file() else {}


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def json_digest(value) -> str:
    return digest(json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode())


class RewriteStage:
    def __init__(self, run: Path):
        self.run = run
        self.file = run / STAGE
        self.doc = _read(self.file)
        self.files = self.doc.setdefault("files", {})
        self.bases = self.doc.setdefault("bases", {})
        # A process can exit on either side of the atomic file replacement.
        if pending := self.doc.pop("pending", None):
            key, entry = pending
            f = run / key
            if f.is_file() and digest(f.read_bytes()) == entry["sha256"]:
                self.files[key] = entry

    def save(self) -> None:
        L.atomic_write(self.file, json.dumps(self.doc, sort_keys=True).encode())

    def replace(self, path: Path, original: bytes, rewritten: bytes, counts: dict, tokens: dict) -> None:
        key = path.relative_to(self.run).as_posix()
        prior = self.files.get(key) or {}
        entry = {
            "original_sha256": prior.get("original_sha256") or digest(original),
            "sha256": digest(rewritten),
            "counts": dict(Counter(prior.get("counts")) + Counter(counts)),
            "tokens": dict(Counter(prior.get("tokens")) + Counter(tokens)),
        }
        # The live protocol can replay these files by digest or give them to a separate
        # process. Keep their exact preimage until the terminal record is complete.
        if path.name in {"packet.json", "pending.json", "refusal.json", "result.json"} and key.split("/", 1)[
            0
        ] in {
            "attempts",
            "controller",
        }:
            entry["live"] = prior["live"] if prior.get("sha256") == digest(original) else original.decode()
            if path.name == "result.json":
                try:
                    entry["original_json_sha256"] = json_digest(json.loads(entry["live"]))
                except (ValueError, UnicodeError):
                    pass  # A malformed reply can be archived but cannot be replayed as JSON.
        self.doc["pending"] = [key, entry]
        self.save()
        L.atomic_write(path, rewritten)
        self.files[key] = entry
        del self.doc["pending"]

    def records(self) -> list[dict]:
        return [
            {
                "path": key,
                "kind": kind,
                "count": count,
                "original_sha256": entry["original_sha256"],
                **(
                    {"original_json_sha256": entry["original_json_sha256"]}
                    if "original_json_sha256" in entry
                    else {}
                ),
                **({"tokens": entry["tokens"]} if kind == "path" else {}),
            }
            for key, entry in sorted(self.files.items())
            for kind, count in sorted(entry["counts"].items())
        ]


def live_json(run: Path, path: Path) -> dict | None:
    """Read exact protocol data after a failed publish, including ambiguous path bases."""
    if not path.is_file():
        return None
    data = path.read_bytes()
    if (run / STAGE).is_file():
        entry = RewriteStage(run).files.get(path.relative_to(run).as_posix()) or {}
        if "live" in entry and entry["sha256"] == digest(data):
            return json.loads(entry["live"])
    return json.loads(data)


def live_packet(run: G.Run, path: Path) -> dict | None:
    packet = live_json(run.path, path)
    if packet is None:
        return None
    # Protocol preimages above retain the original workspace and interpreter for each
    # packet. An unambiguous token can also be expanded directly using the run bases.
    bases: dict[str, Path] | None = None

    def expand(value):
        nonlocal bases
        if isinstance(value, str) and "{{momotron:" in value:
            if bases is None:
                bases = run.plan.run_bases(run.path)
            return paths.expand_paths(value, bases)
        if isinstance(value, list):
            return [expand(item) for item in value]
        if isinstance(value, dict):
            return {key: expand(item) for key, item in value.items()}
        return value

    return {key: expand(value) for key, value in packet.items()}


def indexed_rewrites(run: Path, index: dict | None = None) -> dict[Path, tuple[str, str]]:
    """Map a rewritten path to its original and indexed digests."""
    if index is None:
        index = _read(run / INDEX)
    current = {row["dsn"][5:]: row["sha256"] for row in index.get("files", [])}
    return {
        run / row["path"]: (row["original_sha256"], current[row["path"]])
        for row in index.get("redactions", [])
        if row["path"] in current
    }


def evidence_digest(run: Path, path: Path) -> str:
    """Use the original digest when re-publishing evidence rewritten in place."""
    current = digest(path.read_bytes())
    if (run / STAGE).is_file():
        entry = RewriteStage(run).files.get(path.relative_to(run).as_posix()) or {}
        if entry.get("sha256") == current:
            return entry["original_sha256"]
    original, rewritten = indexed_rewrites(run).get(path, (current, current))
    return original if current == rewritten else current
