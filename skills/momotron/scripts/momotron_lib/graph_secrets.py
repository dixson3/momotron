"""Credential patterns and value-free findings for graph ingress and archives."""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from .errors import MomoError

TOKEN = "token"
SUSPECTED = "suspected"
PATTERNS = (
    ("github-token", TOKEN, re.compile(r"\b(?:ghp|gho|ghs|ghu|github_pat)_[A-Za-z0-9_]{20,}")),
    ("anthropic-key", TOKEN, re.compile(r"\bsk-ant-[A-Za-z0-9_-]{20,}")),
    ("openai-key", TOKEN, re.compile(r"\bsk-[A-Za-z0-9_-]{20,}")),
    ("aws-access-key", TOKEN, re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("slack-token", TOKEN, re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}")),
    (
        "private-key",
        TOKEN,
        re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----"),
    ),
    (
        "assigned-secret",
        SUSPECTED,
        re.compile(r"(?i)\b(?:api[_-]?key|access[_-]?token|secret|password)\b\s*[:=]\s*[\"']?[^\s\"']{8,}"),
    ),
)

ROTATION = "A matched credential was exposed to the worker session and should be rotated."


_EDN_STRING = re.compile(r'"(?:[^"\\]|\\.)*"')


def journal_chunks(text: str) -> Iterator[str]:
    """Yield decoded EDN strings and the unquoted text between them."""
    end = 0
    for match in _EDN_STRING.finditer(text):
        if end != match.start():
            yield text[end : match.start()]
        try:
            yield json.loads(match[0])
        except ValueError:
            yield match[0]
        end = match.end()
    if end != len(text):
        yield text[end:]


def token_values(text: str) -> Iterator[tuple[str, str]]:
    """Yield kinds and matched values for in-process compression only."""
    for kind, classification, pattern in PATTERNS:
        if classification == TOKEN:
            for match in pattern.finditer(text):
                yield kind, match[0]
            text = pattern.sub(" ", text)


def scan_text(text: str, *, replace_suspected: bool = False) -> tuple[str, list[dict]]:
    """Report all pattern matches and replace tokens (and, optionally, suspected matches)."""
    findings = []
    for kind, classification, pattern in PATTERNS:
        if classification == TOKEN or replace_suspected:
            text, count = pattern.subn(f"[REDACTED:{kind}]", text)
        else:
            count = sum(1 for _ in pattern.finditer(text))
        if count:
            findings.append({"kind": kind, "class": classification, "count": count})
    return text, findings


def scan_value(value: Any, location: str = "") -> tuple[Any, list[dict]]:
    """Scan JSON values and keys. A matching key is reported at its containing object."""
    findings: list[dict] = []

    def visit(item: Any, pointer: str) -> Any:
        if isinstance(item, str):
            cleaned, matches = scan_text(item)
            findings.extend({"location": pointer, **match} for match in matches)
            return cleaned
        if isinstance(item, list):
            return [visit(child, f"{pointer}/{i}") for i, child in enumerate(item)]
        if isinstance(item, dict):
            cleaned = {}
            for key, child in item.items():
                name, matches = scan_text(key)
                findings.extend({"location": pointer, **match} for match in matches)
                child_pointer = (
                    pointer if matches else f"{pointer}/{name.replace('~', '~0').replace('/', '~1')}"
                )
                candidate = name
                suffix = 2
                while candidate in cleaned or (candidate != key and candidate in item):
                    candidate = f"{name} ({suffix})"
                    suffix += 1
                cleaned[candidate] = visit(child, child_pointer)
            return cleaned
        return item

    return visit(value, location), findings


def refuse_input(operation: str, **fields: Any) -> None:
    """Refuse operator fields with tokens without including their values in the error."""
    for field, value in fields.items():
        _, matches = scan_value(value)
        for match in matches:
            if match["class"] == TOKEN:
                kind = match["kind"]
                raise MomoError(
                    "secret-in-input",
                    f"{operation} refused a {kind} in {field}",
                    operation=operation,
                    field=field,
                    kind=kind,
                )


def report(run_dir: Path, attempt: str | None = None) -> dict:
    """Return aggregate, value-free findings from persisted attempt records."""
    attempts = run_dir / "attempts"
    files = [attempts / attempt / "attempt.json"] if attempt else sorted(attempts.glob("*/attempt.json"))
    rows = []
    for path in files:
        try:
            evidence = json.loads(path.read_bytes())
        except (FileNotFoundError, ValueError):
            continue
        counts: dict[tuple[str, str], int] = {}
        for entry in evidence.get("redactions", []):
            key = (entry["kind"], entry["class"])
            counts[key] = counts.get(key, 0) + entry["count"]
        rows.extend(
            {"attempt": path.parent.name, "kind": kind, "class": classification, "count": count}
            for (kind, classification), count in counts.items()
        )
    return {
        "redactions": rows,
        **({"redaction_warning": ROTATION} if any(row["class"] == TOKEN for row in rows) else {}),
    }
