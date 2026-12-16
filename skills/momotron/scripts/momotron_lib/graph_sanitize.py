"""Make and verify a separate, sanitized EDN snapshot of a published run."""

from __future__ import annotations

import contextlib
import json
import os
import re
import tempfile
from collections import Counter
from pathlib import Path
from typing import Any

from . import graph_layout as G
from . import graph_record as R
from . import graph_secrets as secrets
from . import graph_tools as T
from .errors import MomoError

MANIFEST = R.GRAPH_SANITIZED_FILE
SCHEMA = "momotron-sanitized-archive/1"
INDEX_SCHEMA = "momotron-artifact-index/1"
GRAPH_MARKER = "[pim:redacted]"
UNAVAILABLE = (
    "command history",
    "actors",
    "checking a value against the command that wrote it",
    "the provenance trace",
    "digests inside copied files (manifest pins, result digests, evidence references) matching the copies",
    "restore",
)
SOURCE_FILES = (R.RESULT_FILE, R.ARCHIVE_FILE, R.GRAPH_FILE)
CONTROL_FILES = {*SOURCE_FILES, R.INDEX_REL, MANIFEST}


def _read_json(path: Path) -> dict:
    try:
        data = json.loads(path.read_bytes())
    except (OSError, ValueError):
        raise MomoError("archive-invalid", "an archive record is missing or unreadable") from None
    if not isinstance(data, dict):
        raise MomoError("archive-invalid", "an archive record is not a JSON object")
    return data


def _literal_list(path: Path) -> list[str]:
    try:
        text = path.read_bytes().decode("utf-8").removeprefix("\ufeff")
    except (OSError, UnicodeError):
        raise MomoError("values-file-invalid", "the values file must be readable UTF-8") from None
    lines = text.split("\n")
    # Rust str::lines removes CR only as part of CRLF.
    return [line for line in [*(line.removesuffix("\r") for line in lines[:-1]), lines[-1]] if line]


def _forms(literal: str) -> set[str]:
    """Match exact text, JSON/EDN string escapes and one nested JSON string."""
    forms = {literal}
    for _ in range(2):
        forms |= {
            json.dumps(value, ensure_ascii=ascii_only)[1:-1]
            for value in forms
            for ascii_only in (True, False)
        }
    # PIM's EDN printer uses unicode escapes for these controls.
    edn_form = "".join(
        f"\\u{ord(char):04x}" if char in "\b\f" else json.dumps(char, ensure_ascii=False)[1:-1]
        for char in literal
    )
    forms.add(edn_form)
    return forms


class Literals:
    def __init__(self, values: list[str]):
        self.values = values
        self.by_form: dict[str, int] = {}
        for i, value in enumerate(values, 1):
            for form in sorted(_forms(value)):
                self.by_form.setdefault(form, i)
        forms = sorted(self.by_form, key=len, reverse=True)
        self.pattern = (
            re.compile("|".join(re.escape(form) for form in forms)) if forms else re.compile(r"(?!)")
        )

    def replace(self, text: str) -> tuple[str, Counter]:
        counts: Counter[int] = Counter()

        def marker(match: re.Match) -> str:
            n = self.by_form[match[0]]
            counts[n] += 1
            return f"[REDACTED:literal-{n}]"

        return self.pattern.sub(marker, text), counts


def _relative(dsn: str) -> Path:
    if not isinstance(dsn, str) or not dsn.startswith("file:"):
        raise MomoError("archive-invalid", "the archive index contains an invalid file DSN")
    relative = Path(dsn[5:])
    if not relative.parts or relative.is_absolute() or ".." in relative.parts or "\x00" in dsn:
        raise MomoError("archive-invalid", "the archive index contains an invalid relative path")
    return relative


def _clean_name(relative: str, literals: Literals) -> str:
    return secrets.scan_text(literals.replace(relative)[0], replace_suspected=True)[0]


def _entry(path: Path, relative: str) -> dict:
    return {"dsn": f"file:{relative}", "sha256": T.sha256_file(path), "bytes": path.stat().st_size}


def _reject_match(relative: str, text: str, literals: Literals) -> None:
    path = _clean_name(relative, literals)
    if literal := literals.pattern.search(text):
        number = literals.by_form[literal[0]]
        raise MomoError(
            "sanitize-incomplete", "a named literal remains in the sanitized copy", path=path, literal=number
        )
    if token := next(secrets.token_values(text), None):
        raise MomoError(
            "sanitize-incomplete", "a token pattern remains in the sanitized copy", path=path, kind=token[0]
        )


def _copy_files(source: Path, dest: Path, literals: Literals) -> tuple[list[dict], list[dict], list[dict]]:
    index = _read_json(source / R.INDEX_REL)
    try:
        files = dict((row["dsn"], row["sha256"]) for row in index["files"])
    except (KeyError, TypeError):
        raise MomoError("archive-invalid", "the source index has invalid file records") from None
    files.setdefault(f"file:{G.RUN_FILE}", T.sha256_file(source / G.RUN_FILE))
    entries, replaced, suspected = [], [], []
    for dsn, expected in sorted(files.items()):
        rel = _relative(dsn)
        name = rel.as_posix()
        file = (source / rel).resolve()
        if name in CONTROL_FILES or rel.parts[0] in R.EXCLUDE_TOP or not file.is_relative_to(source):
            raise MomoError("archive-invalid", "the source index names a reserved or external file")
        _reject_match(name, name, literals)
        before = file.read_bytes()
        if T.sha256_bytes(before) != expected:
            raise MomoError("archive-invalid", "an indexed source file changed", path=name)
        out = dest / rel
        out.parent.mkdir(parents=True, exist_ok=True)
        try:
            text = before.decode("utf-8")
        except UnicodeDecodeError:
            out.write_bytes(before)
        else:
            text, matches = secrets.scan_text(text)
            text, counts = literals.replace(text)
            out.write_bytes(text.encode("utf-8"))
            for row in matches:
                target = suspected if row["class"] == secrets.SUSPECTED else replaced
                target.append({"path": name, "kind": row["kind"], "count": row["count"]})
            replaced.extend({"path": name, "literal": n, "count": count} for n, count in counts.items())
        entries.append(_entry(out, name))
    return entries, replaced, suspected


def _graph_literals(text: str, literals: Literals) -> list[tuple[str, dict]]:
    """Keep PIM's literal numbering aligned with the values file, then add detected forms."""
    targets: list[tuple[str, dict]] = [(value, {"literal": n}) for n, value in enumerate(literals.values, 1)]
    added = set(literals.values)
    for chunk in secrets.journal_chunks(text):
        for kind, value in secrets.token_values(chunk):
            if value not in added:
                targets.append((value, {"kind": kind}))
                added.add(value)
        for match in literals.pattern.finditer(chunk):
            if match[0] not in added:
                targets.append((match[0], {"literal": literals.by_form[match[0]]}))
                added.add(match[0])
    return targets


def _compress(pim: Any, scratch: Path, targets: list[tuple[str, dict]]) -> dict:
    store = G.pim_handle(pim, G.BACKENDS["edn"].uri(scratch), None, scratch)
    try:
        if not callable(getattr(store, "compress", None)):
            raise MomoError("sanitize-unsupported", "the PIM binding does not provide redacting compress")
        if targets:
            return store.compress(redact_value=[value for value, _ in targets])
        return store.compress()
    except pim.PimError as e:
        number = re.search(r"\bliteral (\d+)\b", str(e))
        if number:
            n = int(number[1])
            info = targets[n - 1][1] if 0 < n <= len(targets) else {}
            raise MomoError(
                "sanitize-refused", f"PIM refused compression for literal {n}", pim_literal=n, **info
            ) from None
        raise MomoError("sanitize-refused", "PIM refused compression of the scratch store") from None


def _snapshot(
    pim: Any, source: Path, dest: Path, scratch: Path, result: dict, literals: Literals
) -> tuple[dict, list[dict]]:
    graph = source / R.GRAPH_FILE
    targets = _graph_literals(graph.read_text(encoding="utf-8"), literals)
    try:
        R._transfer(pim, "import", graph, "edn", scratch, result["plan"])
        compressed = _compress(pim, scratch, targets)
        if len(compressed.get("matched", [])) != len(targets):
            raise MomoError("sanitize-refused", "PIM did not report the expected literal counts")
        export = R._transfer(pim, "export", dest / R.GRAPH_FILE, "edn", scratch, result["plan"])
    except MomoError as e:
        if e.code.startswith("sanitize-"):
            raise
        raise MomoError("sanitize-refused", "PIM could not import or export the scratch store") from None
    if export.get("snapshot_seq") is None or any(
        export.get(key) != result["graph"][key] for key in ("head", "store_id", "journal_id")
    ):
        raise MomoError("sanitize-refused", "the PIM snapshot did not preserve the source graph identity")
    counts: Counter[tuple[str, str | int]] = Counter()
    for (_, info), count in zip(targets, compressed.get("matched", []), strict=bool(targets)):
        key, value = next(iter(info.items()))
        counts[key, value] += count
    return export, [
        {"path": R.GRAPH_FILE, key: value, "count": count} for (key, value), count in counts.items() if count
    ]


def _empty_destination(dest: Path) -> None:
    if dest.is_symlink() or (dest.exists() and (not dest.is_dir() or any(dest.iterdir()))):
        raise MomoError("dest-not-empty", "the sanitize destination must be absent or an empty directory")


def _install(staged: Path, dest: Path) -> None:
    created = []
    try:
        for parent in reversed(dest.parents):
            if not parent.exists():
                parent.mkdir()
                created.append(parent)
        _empty_destination(dest)
        os.replace(staged, dest)
    finally:
        for parent in reversed(created):
            with contextlib.suppress(OSError):
                parent.rmdir()  # removes only empty directories this call made


def sanitize(source: Path, dest: Path, values_file: Path, pim: Any) -> dict:
    """Verify, redact and re-index a published EDN archive without opening the original store."""
    source = source.resolve()
    _empty_destination(dest)
    dest = dest.resolve()
    if dest.is_relative_to(source):
        raise MomoError("sanitize-destination", "the destination must be outside the source archive")
    for path in (values_file.absolute(), values_file.resolve()):
        if path.is_relative_to(source) or path.is_relative_to(dest):
            raise MomoError(
                "values-file-location", "the values file must be outside both archive directories"
            )
    if not (source / R.RESULT_FILE).is_file():
        raise MomoError("archive-unpublished", "sanitize requires a published run archive")
    if R.archive_backend(source, None) != "edn":
        raise MomoError("sanitize-unsupported", "Ladybug runs cannot be sanitized (dixson3/pim#119)")
    literals = Literals(_literal_list(values_file))
    anchor = next(parent for parent in dest.parents if parent.is_dir())
    try:
        report = R.verify(source, offline_pim=pim)
        if report["problems"]:
            raise MomoError("archive-invalid", "the source archive does not verify")
        result = report["result_doc"]
        with (
            tempfile.TemporaryDirectory(prefix="momotron-sanitized-copy-", dir=anchor) as staged,
            tempfile.TemporaryDirectory(prefix="momotron-sanitize-store-", dir=anchor) as scratch,
        ):
            copy = Path(staged)
            entries, replaced, suspected = _copy_files(source, copy, literals)
            export, graph_counts = _snapshot(pim, source, copy, Path(scratch), result, literals)
            index = {"schema": INDEX_SCHEMA, "run_id": result["run_id"], "files": entries}
            T._write_json(copy / R.INDEX_REL, index)
            counts: Counter[str] = Counter()
            for chunk in secrets.journal_chunks((copy / R.GRAPH_FILE).read_text(encoding="utf-8")):
                _, matches = secrets.scan_text(chunk)
                counts.update(
                    {row["kind"]: row["count"] for row in matches if row["class"] == secrets.SUSPECTED}
                )
            suspected.extend({"path": R.GRAPH_FILE, "kind": kind, "count": n} for kind, n in counts.items())
            relation = {
                "schema": SCHEMA,
                "sanitized": True,
                "plan": result["plan"],
                "run_id": result["run_id"],
                "source": {
                    **{key: result["graph"][key] for key in ("head", "store_id", "journal_id")},
                    "sha256": {name: T.sha256_file(source / name) for name in SOURCE_FILES},
                },
                "snapshot_seq": export["snapshot_seq"],
                "graph": _entry(copy / R.GRAPH_FILE, R.GRAPH_FILE),
                "index": _entry(copy / R.INDEX_REL, R.INDEX_REL),
                "literals": len(literals.values),
                "replacements": [*replaced, *graph_counts],
                "suspected": suspected,
                "graph_replacements": {"unit": "values", "marker": GRAPH_MARKER},
                "unavailable": list(UNAVAILABLE),
            }
            T._write_json(copy / MANIFEST, relation)
            for file in sorted(copy.rglob("*")):
                if file.is_file():
                    name = file.relative_to(copy).as_posix()
                    text = file.read_bytes().decode("utf-8", "surrogateescape")
                    _reject_match(name, text, literals)
                    if name == R.GRAPH_FILE:
                        for chunk in secrets.journal_chunks(text):
                            _reject_match(name, chunk, literals)
            _install(copy, dest)
    except (OSError, ValueError):
        raise MomoError("sanitize-failed", "the sanitized archive could not be read or written") from None
    return {"result": "ok", "sanitized": True, "dest": _clean_name(str(dest), literals), "relation": relation}


def _digest_problem(directory: Path, dsn: str, expected: str) -> dict | None:
    file = (directory / _relative(dsn)).resolve()
    safe_dsn = secrets.scan_text(dsn, replace_suspected=True)[0]
    if not file.is_relative_to(directory) or not file.is_file():
        return {"dsn": safe_dsn, "problem": "missing-or-external"}
    if T.sha256_file(file) != expected:
        return {"dsn": safe_dsn, "problem": "digest-mismatch"}
    return None


def _against(source: Path, relation: dict) -> list[dict]:
    source = source.resolve()
    stated = relation["source"]
    problems = []
    for name in SOURCE_FILES:
        if problem := _digest_problem(source, f"file:{name}", stated["sha256"][name]):
            problems.append({**problem, "source": True})
    try:
        result = R.read_edn((source / R.RESULT_FILE).read_text(encoding="utf-8"))
        graph = result["graph"]
        archive = _read_json(source / R.ARCHIVE_FILE)
    except (MomoError, OSError, ValueError, KeyError, TypeError):
        return [*problems, {"dsn": f"file:{R.RESULT_FILE}", "problem": "source-identity-unreadable"}]
    for key in ("head", "store_id", "journal_id"):
        if graph.get(key) != stated[key] or archive.get(key) != stated[key]:
            problems.append(
                {"dsn": f"file:{R.RESULT_FILE}", "problem": "source-identity-mismatch", "field": key}
            )
    return problems


def verify(directory: Path, against: Path | None = None) -> dict:
    """Check indexed bytes and the snapshot without opening it or tracing provenance."""
    directory = directory.resolve()
    relation = _read_json(directory / MANIFEST)
    if relation.get("schema") != SCHEMA or relation.get("sanitized") is not True:
        raise MomoError("archive-invalid", "the sanitized relation has an unsupported schema")
    problems = []
    files = []
    try:
        graph_problem = _digest_problem(directory, f"file:{R.GRAPH_FILE}", relation["graph"]["sha256"])
        index_problem = _digest_problem(directory, f"file:{R.INDEX_REL}", relation["index"]["sha256"])
        problems.extend(problem for problem in (graph_problem, index_problem) if problem)
        if index_problem is None:
            index = _read_json(directory / R.INDEX_REL)
            if index["schema"] != INDEX_SCHEMA or index["run_id"] != relation["run_id"]:
                problems.append({"dsn": f"file:{R.INDEX_REL}", "problem": "index-identity-mismatch"})
            files = index["files"]
            for row in files:
                if problem := _digest_problem(directory, row["dsn"], row["sha256"]):
                    problems.append(problem)
        if against is not None:
            problems.extend(_against(against, relation))
    except (KeyError, TypeError, OSError):
        raise MomoError("archive-invalid", "the sanitized manifest or index is unreadable") from None
    return {
        "result": "failed" if problems else "ok",
        "problems": problems,
        "sanitized": True,
        "relation": relation,
        "index_summary": {"files": len(files), "bytes": sum(row.get("bytes", 0) for row in files)},
    }
