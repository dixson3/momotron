# Copyright (c) 2026 James Dixson (dixson3). MIT License.
"""Path tokens used by graph run records."""

from __future__ import annotations

import json
import re
import sys
import unicodedata
import urllib.parse
from collections import Counter
from collections.abc import Iterable, Mapping
from pathlib import Path

from . import skill_root

_TOKENS = re.compile(r"\{\{momotron:([a-z]+)\}\}")


def run_bases(plan: Path, run: Path, *, project: Path, state: Path) -> dict[str, Path]:
    return {
        "run": run,
        "plan": plan,
        "project": project,
        "state": state,
        "skill": skill_root(),
        "home": Path.home().resolve(),
    }


def token(name: str) -> str:
    return "{{momotron:" + name + "}}"


def record_path(path: str | Path, bases: Mapping[str, str | Path]) -> str:
    """Replace the longest base of an absolute path, at a component boundary."""
    value = str(path)
    if not Path(value).is_absolute():
        return value
    for name, base in sorted(bases.items(), key=lambda item: -len(str(item[1]))):
        prefix = str(base)
        if value.startswith(prefix + "/") or (
            value == prefix and (name != "home" or len(Path(prefix).parts) > 2)
        ):
            return token(name) + value[len(prefix) :]
    return value


def expand_paths(text: str, bases: Mapping[str, str | Path]) -> str:
    """Expand known tokens in text using the supplied bases."""
    return _TOKENS.sub(lambda m: str(bases[m[1]]) if m[1] in bases else m[0], text)


# Quotes and whitespace delimit printed paths. Punctuation here delimits common log,
# JSON, EDN and DSN syntax. Letters, digits, dots, hyphens and underscores can continue
# a component, so a sibling with one of those suffixes does not match.
_PATH_END = r"(?=$|\\*/|%2[fF]|[\s\"'`:,;|<>()\[\]{}=?!#\x00])"
_SLASH = r"(?:\\*/|%2[fF])"
_HOME_PATTERN = rf"{_SLASH}(?:(?:Users|home){_SLASH}[\w.+@-]+|root){_SLASH}"
_PERCENT_ESCAPE = re.compile(r"%[0-9A-Fa-f]{2}")


def add_base(
    bases: dict[str, list[str]],
    name: str,
    value: str | Path | None,
    *,
    outside: Path | None = None,
    canonical: Path | None = None,
) -> None:
    """Keep the spelling supplied at run time and the spelling it resolves to."""
    if not isinstance(value, (str, Path)):
        return
    path = Path(value)
    if not path.is_absolute() or len(path.parts) < 3:
        return
    try:
        resolved = canonical if canonical is not None else path.resolve()
    except (OSError, RuntimeError, ValueError):
        return
    for spelling in (str(value).rstrip("/"), str(resolved)):
        if (
            outside is not None
            and resolved.is_relative_to(outside)
            and Path(spelling).is_relative_to(outside)
        ):
            continue
        aliases = bases.setdefault(name, [])
        if spelling not in aliases:
            aliases.append(spelling)


def add_layout_aliases(
    bases: dict[str, list[str]],
    layout: Mapping[str, Path],
    *,
    project: str | Path | None = None,
    plan: str | Path | None = None,
) -> None:
    """Register paths spelled through a caller’s project or plan alias."""
    state, run = layout["state"], layout["run"]
    if isinstance(project, (str, Path)):
        project = Path(project)
        add_base(bases, "project", project, canonical=layout["project"])
        for name in ("state", "plan", "run"):
            if layout[name].is_relative_to(layout["project"]):
                relative = layout[name].relative_to(layout["project"])
                add_base(bases, name, project / relative, canonical=layout[name])
    if isinstance(plan, (str, Path)):
        plan = Path(plan)
        add_base(bases, "plan", plan, canonical=layout["plan"])
        if state == layout["plan"]:
            add_base(bases, "run", plan / run.relative_to(state), canonical=run)
            if plan.parent.parts[-2:] == (".momotron", "plans"):
                add_base(bases, "project", plan.parents[2], canonical=layout["project"])


def _spellings(value: str, macos: bool) -> set[str]:
    forms = {value}
    if macos:
        forms.update((value.upper(), value.casefold()))
        forms = {unicodedata.normalize(form, spelling) for form in ("NFC", "NFD") for spelling in forms}
    spellings = set(forms)
    for form in forms:
        for ascii_only in (False, True):
            escaped = json.dumps(form, ensure_ascii=ascii_only)[1:-1]
            for text in (escaped, escaped.replace("/", r"\/")):
                spellings.update((text, json.dumps(text, ensure_ascii=ascii_only)[1:-1]))
        spellings.update(urllib.parse.quote(form, safe=safe) for safe in ("/", ""))
    return spellings


def _literal(value: str) -> str:
    # Hex digits in percent encodings are case-insensitive even on a case-sensitive file system.
    start = 0
    parts = []
    for match in _PERCENT_ESCAPE.finditer(value):
        parts.extend((re.escape(value[start : match.start()]), f"(?i:{match[0]})"))
        start = match.end()
    return "".join(parts) + re.escape(value[start:])


class PathMatcher:
    """Rewrite bounded paths and report any remaining known prefixes."""

    def __init__(self, bases: dict[str, list[str]]):
        macos = sys.platform == "darwin"
        spellings = {}
        for name in ("run", "plan", "state", "project", "workspace", "skill", "python", "acpx", "home"):
            for value in bases.get(name, []):
                for spelling in sorted(_spellings(value, macos)):
                    key = spelling.casefold() if macos else spelling
                    spellings.setdefault(key, (spelling, name))
        ordered = sorted(spellings.values(), key=lambda item: -len(item[0]))
        self.kinds = {f"p{i}": name for i, (_, name) in enumerate(ordered)}
        known = [f"(?P<p{i}>{_literal(value)})" for i, (value, _) in enumerate(ordered)]
        flags = re.IGNORECASE if macos else 0
        self.replace_pattern = re.compile("(?:" + "|".join(known) + ")" + _PATH_END, flags) if known else None
        self.scan_pattern = re.compile("|".join([*known, f"(?:{_HOME_PATTERN})"]), flags)

    def replace(self, text: str) -> tuple[str, dict[str, int]]:
        counts: Counter[str] = Counter()
        if self.replace_pattern is None:
            return text, {}

        def replace(match: re.Match[str]) -> str:
            name = self.kinds[match.lastgroup or ""]
            counts[name] += 1
            return token(name)

        return self.replace_pattern.sub(replace, text), dict(sorted(counts.items()))

    def scan(self, run: Path, files: Iterable[str]) -> list[dict]:
        found = []
        for relative in files:
            try:
                text = (run / relative).read_bytes().decode()
            except (UnicodeDecodeError, OSError):
                continue
            counts = Counter(
                self.kinds.get(m.lastgroup or "", "home-pattern") for m in self.scan_pattern.finditer(text)
            )
            found.extend(
                {"path": relative, "kind": name, "count": count} for name, count in sorted(counts.items())
            )
        return found
