"""Formatting and seed matching for opt-in plan directory names."""

from __future__ import annotations

import re
import secrets
from functools import lru_cache
from itertools import combinations
from string import ascii_letters, ascii_lowercase, digits

from .errors import MomoError

PLAN_NAME_LIMIT = 63
PLAN_NAME_RE = re.compile(rf"^[A-Za-z][A-Za-z0-9_.-]{{0,{PLAN_NAME_LIMIT - 1}}}$")
DEFAULT_SEQUENCE_WIDTH = 3
SUFFIX_LENGTH = 5
SUFFIX_ALPHABET = ascii_lowercase + digits

_FIELDS = ("{seq}", "{hash}", "{name}")
_TOKEN = re.compile(r"(\{seq\}|\{hash\}|\{name\})")
_LITERAL = re.compile(r"[A-Za-z0-9_.-]*")
_SUFFIX = re.compile(rf"[a-z0-9]{{{SUFFIX_LENGTH}}}")
_LETTERS = frozenset(ascii_letters)
_ALIAS_CHARS = frozenset(ascii_letters + digits + "_.-")
_DIGITS = frozenset(digits)
_SUFFIX_CHARS = frozenset(SUFFIX_ALPHABET)


def valid_sequence_width(value: object) -> bool:
    return type(value) is int and 1 <= value <= PLAN_NAME_LIMIT


def _unambiguous(parts: tuple[str, ...], variable_length: int) -> bool:
    # Each possible split of the sequence and name is a row of allowed character sets.
    # It suffices to compare the longest rows: any shorter ambiguity can be extended
    # by adding the same letters at the end of the name when it follows seq, or after
    # its first letter when it precedes seq. Two rows overlap if every column overlaps.
    rows = []
    for sequence_length in range(1, variable_length):
        name_length = variable_length - sequence_length
        fields = {
            "{seq}": [_DIGITS] * sequence_length,
            "{hash}": [_SUFFIX_CHARS] * SUFFIX_LENGTH,
            "{name}": [_LETTERS] + [_ALIAS_CHARS] * (name_length - 1),
        }
        row = []
        for part in parts:
            row.extend(fields[part] if part in fields else [frozenset(char) for char in part])
        rows.append(row)
    return not any(
        all(not left.isdisjoint(right) for left, right in zip(a, b, strict=True))
        for a, b in combinations(rows, 2)
    )


@lru_cache(maxsize=128)
def template_parts(template: str) -> tuple[str, ...]:
    """Validate the template syntax and its field boundaries independently of padding."""
    parts = tuple(_TOKEN.split(template))
    if len(parts) != 7 or set(parts[1::2]) != set(_FIELDS):
        raise ValueError("expected {seq}, {hash} and {name} exactly once each")
    literals = parts[::2]
    if any(not _LITERAL.fullmatch(literal) for literal in literals):
        raise ValueError(
            "template literals may contain only ASCII letters, digits, underscores, dots and hyphens"
        )
    prefix = parts[0]
    if (prefix and prefix[0] not in _LETTERS) or (not prefix and parts[1] != "{name}"):
        raise ValueError("every generated identifier must start with an ASCII letter")
    variable_length = PLAN_NAME_LIMIT - sum(map(len, literals)) - SUFFIX_LENGTH
    if variable_length < 2:
        raise ValueError(f"template cannot produce an identifier within {PLAN_NAME_LIMIT} characters")
    if not _unambiguous(parts, variable_length):
        raise ValueError("template has ambiguous {seq} and {name} boundaries")
    return parts


class PlanNameTemplate:
    """A validated naming template compiled for the resolved sequence width."""

    def __init__(self, template: str, sequence_width: int):
        if not valid_sequence_width(sequence_width):
            raise ValueError(f"sequence width must be between 1 and {PLAN_NAME_LIMIT}")
        self.parts = template_parts(template)
        self.sequence_width = sequence_width
        minimum_length = sum(map(len, self.parts[::2])) + sequence_width + SUFFIX_LENGTH + 1
        if minimum_length > PLAN_NAME_LIMIT:
            raise ValueError(
                f"template and sequence width exceed the {PLAN_NAME_LIMIT}-character identifier limit"
            )
        fields = {
            "{seq}": rf"(?P<seq>[0-9]{{{sequence_width},}})",
            "{hash}": _SUFFIX.pattern,
            "{name}": r"[A-Za-z][A-Za-z0-9_.-]*",
        }
        self.pattern = re.compile("".join(fields.get(part, re.escape(part)) for part in self.parts))

    def format(self, sequence: int, suffix: str, name: str) -> str:
        """Render a complete alias or fail before the caller creates it."""
        if not PLAN_NAME_RE.fullmatch(name):
            raise MomoError("usage", f"plan name {name!r} must match {PLAN_NAME_RE.pattern}")
        if type(sequence) is not int or not 0 < sequence < 10**PLAN_NAME_LIMIT:
            raise MomoError(
                "usage", f"plan sequence must be a positive integer of at most {PLAN_NAME_LIMIT} digits"
            )
        if not _SUFFIX.fullmatch(suffix):
            raise MomoError(
                "usage", f"plan suffix must contain {SUFFIX_LENGTH} lowercase ASCII letters or digits"
            )
        fields = {"{seq}": str(sequence).zfill(self.sequence_width), "{hash}": suffix, "{name}": name}
        identifier = "".join(fields.get(part, part) for part in self.parts)
        if not PLAN_NAME_RE.fullmatch(identifier):
            raise MomoError("usage", f"generated plan name {identifier!r} must match {PLAN_NAME_RE.pattern}")
        return identifier

    def candidate(self, sequence: int, name: str) -> str:
        suffix = "".join(secrets.choice(SUFFIX_ALPHABET) for _ in range(SUFFIX_LENGTH))
        return self.format(sequence, suffix, name)

    def match_seed(self, identifier: str) -> int | None:
        if not PLAN_NAME_RE.fullmatch(identifier):
            return None
        match = self.pattern.fullmatch(identifier)
        return int(match["seq"]) if match else None
