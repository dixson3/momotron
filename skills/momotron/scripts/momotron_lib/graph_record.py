# Copyright (c) 2026 James Dixson (dixson3). MIT License.
"""Plan results and replayable provenance (momotron-graph-runtime: ``record``).

Publishing a finished run (``publish``), in this order:

1. **Stop new claims, settle.** Refuse while a controller prompt is running; take the controller
   lease (``graph_execute.Controller``) for the whole publish and settle every pending
   submission.
2. **Terminal outcome.** ``completed`` when every owner of the executing mount is closed, else
   only an explicit terminal ``exception`` (operator decision, with a reason).
3. **Evidence.** Credentials are redacted in the run's evidence files (attempt records, logs,
   prompts, receipts, artifacts) before anything is hashed; each redaction is recorded
   (path, pattern kind, count, original sha256 — never the value). Worker artifacts that results
   reference are copied from the workspace into ``artifacts/workspace/`` at their checked digest.
   The artifact index (``artifacts/index.json``: the files of the run directory with sha256,
   except the live store, ``graph.edn``, ``result.edn``, ``archive.json``, the mutable
   lease/heartbeat file ``controller.json`` and the files three rules leave out) is written.
   The rules, in order: ``cache`` (editor and interpreter caches and Momotron's transient files,
   never a file the record names by path), ``unpinned-input`` (a file under ``inputs/`` the
   manifest does not pin) and ``git-ignored``. A file the record depends on that Git ignores is
   not dropped: publish is refused (``evidence-ignored``). The index records the rules applied
   (``exclusion``) and each file left out (``excluded``); verification reads only listed files.
4. **Graph.** The terminal outcome and the index digest are recorded in the graph (a
   ``momotron-result`` node in the planning namespace, once).
5. **Export.** The binding exports the full journal to ``graph.edn`` at a head recorded in
   ``archive.json``. An interrupted publish exports again and must reach the same terminal head
   (``head-moved`` otherwise).
6. **Verify, then publish.** Every indexed file, the export and the graph's evidence refs are
   verified; ``result.edn`` is written atomically **last**. Its ``file:`` DSNs resolve against
   its own directory (the run directory); the live store is kept.

``verify`` and ``inspect`` work offline (``offline:graph.edn``, read-only, no owner).
``restore`` forks the export into a fresh store with a new identity and answers the same
provenance queries.
"""

from __future__ import annotations

import fnmatch
import json
import os
import re
import shutil
import subprocess
import tempfile
import urllib.parse
from collections import Counter
from pathlib import Path
from typing import Any

from . import config as cfgmod
from . import graph_execute as X
from . import graph_layout as G
from . import graph_paths as paths
from . import graph_planning as P
from . import graph_policy as Y
from . import graph_rewrites as rewrites
from . import graph_secrets as secrets
from . import graph_tools as T
from . import ledger as L
from . import observer_publish as observer
from . import pim_backend as PB
from .errors import MomoError

RESULT_FILE, GRAPH_FILE, ARCHIVE_FILE = "result.edn", "graph.edn", "archive.json"
GRAPH_SANITIZED_FILE = "sanitized.json"
INDEX_REL = rewrites.INDEX
RESULT_FORMAT, RESULT_VERSION = "momotron-result", 1
RESULT_LABEL = "momotron-result"
CRASH_ENV = "MOMOTRON_RECORD_CRASH"  # test fault injection: after-terminal | after-export
EXCLUDE_TOP = {
    "store",
    GRAPH_FILE,
    RESULT_FILE,
    ARCHIVE_FILE,
    "graph.partial.edn",
    X.CONTROLLER_FILE,
    "control.json",
    "supervision.json",
    "service-home",
    "snapshot.json",
    "handoffs.json",
    "owned",
    rewrites.STAGE,
}
EVIDENCE_DIRS = ("attempts", "controller", "sessions", "artifacts")
# -- what the artifact index lists ------------------------------------------------------------
# A record file is one the published record names or verification reads. A named file is a
# record file the record identifies by path: a pinned input, or a listed snapshot copy.
RECORD_DIRS = ("attempts", "sessions", "controller", "artifacts")
RECORD_TOP = ("run.json", GRAPH_FILE, RESULT_FILE, ARCHIVE_FILE, INDEX_REL)
_REVISION_INPUT = re.compile(r"^inputs/revisions/[0-9a-f]{64}\.edn$")
_REVISION_NOTES = re.compile(r"revisions/[0-9a-f]{64}\.notes\.json")
_GIT_ENV_DROP = ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE")
GIT_TIMEOUT = 30


def is_cache(rel: Path) -> bool:
    """Rule ``cache``: machine-local files (editor and interpreter caches, lock files, Momotron's
    and pim's temporaries). The names come from the table that also feeds the ignore rules
    ``momotron init`` writes (``config.MACHINE_LOCAL_*``)."""
    return not cfgmod.MACHINE_LOCAL_DIRS.isdisjoint(rel.parts[:-1]) or any(
        fnmatch.fnmatchcase(part, pattern) for part in rel.parts for pattern in cfgmod.MACHINE_LOCAL_FILES
    )


def pinned_inputs(run_dir: Path) -> set[str]:
    """Run-relative paths of the files run start pinned under ``inputs/`` (its manifest)."""
    try:
        m = json.loads((run_dir / "inputs" / "manifest.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise MomoError("archive-invalid", f"the inputs manifest of {run_dir} cannot be read: {e}") from e
    from . import okf_pins

    pins = okf_pins.verify(run_dir)
    out = {"inputs/manifest.json", "inputs/tools/registry.json"}
    out.update(f"inputs/okf/{name}" for name in pins.get("files", {}))
    for key in ("plan", "planning"):
        if (m.get(key) or {}).get("file"):
            out.add(f"inputs/{m[key]['file']}")
    for pid, proc in (m.get("processes") or {}).items():
        base = proc.get("dir") or f"processes/{pid}"
        out |= {f"inputs/{base}/{name}" for name in proc.get("files") or {}}
    for name, tool in ((m.get("bundled_tools") or {}).get("tools") or {}).items():
        if tool.get("script"):
            script = f"inputs/tools/{tool['script']}"
            out.add(script)
            if name == "okf-sync-stage":
                # The second adapter lock is copied next to the private stage helper.
                path = run_dir / (script + ".lock")
                if path.exists() or path.is_symlink():
                    expected = pins.get("files", {}).get("adapter/okf_adapter.py.lock")
                    if path.is_symlink() or not path.is_file() or _sha(path) != expected:
                        raise MomoError(
                            "archive-invalid", "The staged helper lock differs from the pinned adapter lock"
                        )
                    out.add(script + ".lock")
    for g in m.get("guidance") or []:
        if g.get("file"):
            out.add(f"inputs/{g['file']}")
    return out


def is_record_file(key: str, pinned: set[str]) -> bool:
    return (
        key in RECORD_TOP
        or key in pinned
        or bool(_REVISION_INPUT.match(key) or _REVISION_NOTES.fullmatch(key))
        or key.split("/", 1)[0] in RECORD_DIRS
    )


def _git(cwd: Path, *args: str, stdin: str | None = None) -> subprocess.CompletedProcess | None:
    """Run git in ``cwd`` for the ignore check; None when there is no git executable. Variables
    that point git at another repository are dropped, so the run directory's own is consulted."""
    env = {k: v for k, v in os.environ.items() if k not in _GIT_ENV_DROP}
    try:
        PB.discard_read_view()
        return subprocess.run(
            ["git", "-C", str(cwd), *args],
            input=stdin,
            capture_output=True,
            text=True,
            timeout=GIT_TIMEOUT,
            env=env,
        )
    except FileNotFoundError:
        return None
    except (OSError, subprocess.TimeoutExpired) as e:
        raise MomoError("git-check-failed", f"git {args[0]} could not be run in {cwd}: {e}") from e


def _git_failed(cwd: Path, what: str, proc: subprocess.CompletedProcess) -> MomoError:
    return MomoError(
        "git-check-failed",
        f"git {what} failed in {cwd} (exit {proc.returncode}): {proc.stderr.strip() or proc.stdout.strip()}. "
        "Nothing was published; the artifact index is not built without a definite answer from Git.",
        exit=proc.returncode,
    )


def git_ignored(run_dir: Path, keys: list[str]) -> tuple[str, set[str]]:
    """Which of the run-relative ``keys`` Git ignores, and the case that held: ``no-git`` (no
    executable), ``not-a-work-tree``, ``run-ignored`` (the run directory itself or its run.json
    is ignored, so the project does not track its runs) or ``consulted``. Only ``consulted``
    yields ignored paths. A file Git tracks is never reported. Any other git failure raises."""
    inside = _git(run_dir, "rev-parse", "--is-inside-work-tree")
    if inside is None:
        return "no-git", set()
    if inside.returncode != 0:
        if "not a git repository" in inside.stderr.lower():
            return "not-a-work-tree", set()
        raise _git_failed(run_dir, "rev-parse", inside)
    if inside.stdout.strip() != "true":  # inside a .git directory
        return "not-a-work-tree", set()

    def check(paths: list[str], *flags: str) -> str:
        proc = _git(run_dir, "check-ignore", "-z", "--stdin", *flags, stdin="\0".join(paths) + "\0")
        if proc is None or proc.returncode > 1:  # 0: some ignored, 1: none ignored
            raise (
                _git_failed(run_dir, "check-ignore", proc)
                if proc
                else MomoError("git-check-failed", "the git executable disappeared during the ignore check")
            )
        return proc.stdout

    if check([str(run_dir), str(run_dir / "run.json")], "--no-index"):
        return "run-ignored", set()
    return "consulted", {p for p in check(keys).split("\0") if p}


def git_ignore_sources(run_dir: Path, keys: list[str]) -> dict[str, dict]:
    """The pattern and file that make Git ignore each of ``keys`` (``check-ignore -v``)."""
    proc = _git(run_dir, "check-ignore", "-z", "--stdin", "-v", stdin="\0".join(keys) + "\0")
    if proc is None or proc.returncode > 1:
        return {}
    fields = proc.stdout.split("\0")
    out = {}
    for source, line, pattern, path in zip(
        fields[0::4], fields[1::4], fields[2::4], fields[3::4], strict=False
    ):
        if not pattern.startswith("!"):
            out[path] = {"pattern": pattern, "source": source, "line": int(line) if line.isdigit() else None}
    return out


def _crash(point: str) -> None:
    if os.environ.get(CRASH_ENV) == point:
        os._exit(71)


def _sha(path: Path) -> str:
    return T.sha256_file(path)


# ------------------------------------------------------------------------------ EDN


def edn(value: Any, indent: int = 0) -> str:
    """A small EDN writer for result.edn (string keys, vectors, maps, scalars)."""
    pad = " " * (indent + 1)
    if value is None:
        return "nil"
    if value is True:
        return "true"
    if value is False:
        return "false"
    if isinstance(value, int | float):
        return json.dumps(value)
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, dict):
        if not value:
            return "{}"
        items = [f"{edn(str(k))} {edn(v, indent + 1)}" for k, v in value.items()]
        return "{" + ("\n" + pad).join(items) + "}"
    if isinstance(value, list | tuple):
        if not value:
            return "[]"
        return "[" + ("\n" + pad).join(edn(v, indent + 1) for v in value) + "]"
    raise TypeError(f"cannot write {type(value).__name__} as EDN")


_TOKEN = re.compile(
    r'\s*(?:,\s*)*("(?:[^"\\]|\\.)*"|[\[\]{}]|nil|true|false|-?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?)'
)


def read_edn(text: str) -> Any:
    """Read the EDN subset :func:`edn` writes."""
    pos = 0

    def nxt() -> str:
        nonlocal pos
        m = _TOKEN.match(text, pos)
        if not m:
            raise MomoError("archive-invalid", f"result.edn: unreadable EDN at offset {pos}")
        pos = m.end()
        return m.group(1)

    def val(tok: str) -> Any:
        if tok == "{":
            out = {}
            while (t := nxt()) != "}":
                out[val(t)] = val(nxt())
            return out
        if tok == "[":
            items = []
            while (t := nxt()) != "]":
                items.append(val(t))
            return items
        if tok in ("nil", "true", "false"):
            return {"nil": None, "true": True, "false": False}[tok]
        try:
            return json.loads(tok)
        except ValueError as exc:
            raise ValueError("invalid scalar in archive") from exc

    out = val(nxt())
    if text[pos:].strip():
        raise MomoError("archive-invalid", "result.edn: trailing data")
    return out


# --------------------------------------------------------------------- graph transfer


def file_dsn(path: Path) -> str:
    """A pim file DSN for an absolute path (spaces and reserved characters percent-encoded)."""
    return "file:" + urllib.parse.quote(str(Path(path).resolve()), safe="/")


def _transfer(pim: Any, op: str, path: Path, backend: str, store_dir: Path, plan: str) -> dict:
    """Export or fork a run store using the binding's normal store error handling."""
    uri = G.BACKENDS[backend].uri(store_dir)
    verb = getattr(pim, f"graph_{op}")
    source = file_dsn(path)
    if op != "export":
        PB.discard_read_view()

    def transfer(wait: int | None = None) -> dict:
        return verb(source, store=uri, lock_timeout_ms=wait)

    try:
        if backend == "edn":
            return PB.edn_call(
                pim, store_dir / G.EDN_STORE_FILE, f"graph-{op}", transfer, writes=op != "export", plan=plan
            )
        return transfer()
    except pim.PimError as e:
        raise PB.pim_error(e, f"graph-{op}") from None


# --------------------------------------------------------------------- redaction


def _redact_text(text: str) -> tuple[str, dict[str, int]]:
    cleaned, findings = secrets.scan_text(text, replace_suspected=True)
    return cleaned, {row["kind"]: row["count"] for row in findings}


# ------------------------------------------------------------------------ publish


class Recorder:
    """Publish one run of a plan (the live store is open through the planner)."""

    def __init__(self, pl: P.Planner, workspace: Path | None = None):
        from .observer_control import capture_generation

        self.pl, self.run = pl, pl.run
        self.control_generation = getattr(pl, "control_generation", None)
        if self.control_generation is None:
            self.control_generation = capture_generation(self.run, read_only=True)
        self.workspace_hint = Path(workspace) if workspace else None
        self.workspace = self.workspace_hint.resolve() if self.workspace_hint else None
        self.pol = Y.Policy(pl)

    def _path_matcher(self, stage: rewrites.RewriteStage) -> paths.PathMatcher:
        run = self.run.path
        plan = self.run.plan
        fixed = plan.run_bases(run)
        for name, value in fixed.items():
            paths.add_base(stage.bases, name, value)
        paths.add_layout_aliases(stage.bases, fixed, project=plan.given_project_root, plan=plan.given_path)
        paths.add_base(stage.bases, "home", Path.home())

        project = fixed["project"]
        paths.add_base(stage.bases, "workspace", self.workspace_hint, outside=project)
        paths.add_base(stage.bases, "workspace", self.workspace, outside=project)
        for directory, pattern in (
            ("attempts", "*/packet.json"),
            ("controller", "*/packet.json"),
            ("controller", "*/receipt.json"),
            ("sessions", "*.json"),
        ):
            for f in sorted((run / directory).glob(pattern)):
                try:
                    doc = rewrites.live_json(run, f)
                except (OSError, ValueError):
                    continue
                if not isinstance(doc, dict):
                    continue
                paths.add_base(
                    stage.bases, "workspace", doc.get("workspace") or doc.get("cwd"), outside=project
                )
                paths.add_base(stage.bases, "workspace", doc.get("workspace_given"), outside=project)
                paths.add_layout_aliases(
                    stage.bases, fixed, project=doc.get("project_given"), plan=doc.get("plan_given")
                )
                if doc.get("mode") == "native" and doc.get("protocol") == 1:
                    paths.add_base(stage.bases, "python", doc.get("python"))
                    paths.add_base(stage.bases, "acpx", doc.get("exe"))
                verbs = doc.get("verbs")
                for argv in verbs.values() if isinstance(verbs, dict) else ():
                    if isinstance(argv, list) and argv and isinstance(argv[0], str):
                        paths.add_base(stage.bases, "python", argv[0])
        return paths.PathMatcher(stage.bases)

    def _redact(
        self, stage: rewrites.RewriteStage, matcher: paths.PathMatcher, kept: list[str]
    ) -> list[dict]:
        run = self.run.path
        for key in kept:
            if key.split("/", 1)[0] not in EVIDENCE_DIRS:
                continue
            f = run / key
            try:
                original = f.read_bytes()
                text = original.decode()
            except (UnicodeDecodeError, OSError):
                continue
            text, counts = _redact_text(text)
            text, tokens = matcher.replace(text)
            if tokens:
                counts["path"] = sum(tokens.values())
            if counts:
                stage.replace(f, original, text.encode(), counts, tokens)
        return stage.records()

    def _snapshot_name(self, value: str, pending: Path) -> str | None:
        """Normalize older artifact names while keeping the snapshot below its own root."""
        path = Path(value)
        if path.is_absolute() or ".." in path.parts:
            packet = rewrites.live_packet(self.run, pending.with_name("packet.json")) or {}
            workspace = packet.get("workspace") or self.workspace
            if not workspace:
                return None
            root = Path(workspace).resolve()
            full = (root / path).resolve()
            if not full.is_relative_to(root):
                return None
            path = full.relative_to(root)
        return path.as_posix() if path.parts else None

    def _workspace_snapshot(self) -> list[tuple[dict, Path | None]]:
        """Plan snapshot copies from accepted results and the current workspace bytes."""
        out = []
        for pf in sorted((self.run.path / "attempts").glob("*/pending.json")):
            pending = rewrites.live_json(self.run.path, pf)
            if pending is None:
                continue
            arts = (
                ((pending.get("result") or {}).get("artifacts"))
                if pending.get("kind") == "complete"
                else None
            )
            for name, digest in sorted((arts or {}).items()):
                rel = self._snapshot_name(name, pf)
                if rel is None:
                    continue
                dest = self.run.path / "artifacts" / "workspace" / rel
                entry = {"path": rel, "attempt": pending["attempt"], "sha256": digest}
                key = f"artifacts/workspace/{rel}"
                if dest.is_file() and rewrites.evidence_digest(self.run.path, dest) == digest:
                    out.append(({**entry, "copied": key}, None))
                    continue
                src = (self.workspace / rel) if self.workspace else None
                if src is not None and src.is_file() and _sha(src) == digest:
                    out.append(({**entry, "copied": key}, src))
                else:
                    out.append(
                        ({**entry, "copied": None, "note": "changed or missing in the workspace"}, None)
                    )
        return out

    def _snapshot_workspace(self, specs: list[tuple[dict, Path | None]]) -> list[dict]:
        """Copy artifacts only after the confidentiality preflight has passed."""
        for entry, source in specs:
            if source is not None:
                dest = self.run.path / entry["copied"]
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(source, dest)
        return [entry for entry, _ in specs]

    def _drift(self, accepted: set[str] | None = None) -> list[dict] | None:
        """Declared artifacts whose workspace file differs from the digest of the last accepted
        attempt that declared the path (``observed_sha256`` None: the file is gone). A path that
        only differs from an earlier attempt's digest is not drift: a later task rewrote it and
        declared it again. None when publish was given no workspace to compare with."""
        if self.workspace is None:
            return None
        last: dict[str, tuple[tuple, str, str]] = {}
        for pf in (self.run.path / "attempts").glob("*/pending.json"):
            pending = rewrites.live_json(self.run.path, pf) or {}
            arts = (
                (pending.get("result") or {}).get("artifacts") if pending.get("kind") == "complete" else None
            )
            if not arts or (X._read(pf.parent / "ack.json") or {}).get("refused"):
                continue
            if accepted is not None and pf.parent.name not in accepted:
                raise MomoError("checks-incomplete", "artifact declaration lacks an accepted task")
            # runs accepted before accepted_seq existed fall back to time, then to the id
            order = (
                pending.get("accepted_seq") or 0,
                pending.get("persisted_at") or "",
                pf.stat().st_mtime_ns,
                pending["attempt"],
            )
            for name, digest in arts.items():
                rel = self._snapshot_name(name, pf)
                if rel is not None and (rel not in last or order > last[rel][0]):
                    last[rel] = (order, pending["attempt"], digest)
        out = []
        for rel, (_, attempt, digest) in sorted(last.items()):
            f = self.workspace / rel
            observed = _sha(f) if f.is_file() else None
            if observed != digest:
                out.append(
                    {"path": rel, "attempt": attempt, "accepted_sha256": digest, "observed_sha256": observed}
                )
        return out

    def _stored_drift(self) -> list[dict] | None:
        idx = X._read(self.run.path / INDEX_REL) or {}
        return idx.get("drift")

    def _index_paths(
        self, snapshot: list[dict], *, preflight: bool = False
    ) -> tuple[list[str], dict, list[dict]]:
        """Select indexed files using cache, pinned input and Git exclusions, in that order.
        An ignored record file blocks publication because a clone would lack that file."""
        run = self.run.path
        pinned = pinned_inputs(run)
        named = pinned | {e["copied"] for e in snapshot if e.get("copied")}
        paths_kept, excluded = [], []
        # Skip private trees before traversal. Adapter queues change independently
        # of publication and may contain sockets, credentials and transient locks.
        files = (p for p in run.iterdir() if p.name not in EXCLUDE_TOP)
        for f in sorted(
            item for p in files for item in (p.rglob("*") if p.is_dir() and not p.is_symlink() else (p,))
        ):
            rel = f.relative_to(run)
            key = rel.as_posix()
            if (
                (len(rel.parts) == 3 and rel.match("attempts/*/verification.json"))
                or key == INDEX_REL
                or not f.is_file()
            ):
                continue
            if key not in named and is_cache(rel):
                excluded.append({"path": key, "rule": "cache"})
            elif rel.parts[0] == "inputs" and not is_record_file(key, pinned):
                excluded.append({"path": key, "rule": "unpinned-input"})
            else:
                paths_kept.append(key)
        # files publish writes later are record files too: an ignore rule for them is refused
        case, ignored = git_ignored(run, sorted({*paths_kept, *RECORD_TOP}))
        refused = sorted(k for k in ignored if is_record_file(k, pinned))
        if refused and not preflight:
            why = git_ignore_sources(run, refused)
            raise MomoError(
                "evidence-ignored",
                f"Git ignores {len(refused)} file(s) required by the record. "
                "Ignore the entire local run directory, or narrow the conflicting rule, then publish again.",
                files=[{"path": k, **why.get(k, {})} for k in refused],
                remedies=["ignore the entire run directory", "narrow the conflicting ignore rule"],
            )
        excluded += [{"path": k, "rule": "git-ignored"} for k in sorted(ignored)]
        rules = ["cache", "unpinned-input", *(["git-ignored"] if case == "consulted" else [])]
        return (
            [key for key in paths_kept if key not in ignored],
            {"rules": rules, "git": case},
            sorted(excluded, key=lambda e: e["path"]),
        )

    def _index(self, kept: list[str]) -> list[dict]:
        run = self.run.path
        return [
            {"dsn": f"file:{key}", "sha256": _sha(run / key), "bytes": (run / key).stat().st_size}
            for key in kept
        ]

    def _secret_findings(self, snapshot: list[tuple[dict, Path | None]]) -> list[dict]:
        """Scan the journal and indexed files that publication cannot rewrite."""
        kept, _, _ = self._index_paths([entry for entry, _ in snapshot], preflight=True)
        candidates = {key: self.run.path / key for key in kept}
        candidates.update({entry["copied"]: source for entry, source in snapshot if source is not None})
        findings = []
        with tempfile.TemporaryDirectory(prefix="momotron-secret-scan-", dir=self.run.path.parent) as td:
            export = Path(td) / GRAPH_FILE
            _transfer(self.pl.pim, "export", export, self.run.backend, self.run.store_dir, self.run.plan.name)
            journal: Counter[tuple[str, str]] = Counter()
            for chunk in secrets.journal_chunks(export.read_text(encoding="utf-8")):
                _, matches = secrets.scan_text(chunk)
                for row in matches:
                    journal[row["kind"], row["class"]] += row["count"]
            findings.extend(
                {"path": GRAPH_FILE, "kind": kind, "class": classification, "count": count}
                for (kind, classification), count in journal.items()
            )
        for key, file in sorted(candidates.items()):
            name, in_name = secrets.scan_text(key, replace_suspected=True)
            findings.extend({"path": name, **row} for row in in_name)
            data = file.read_bytes()
            if key.split("/", 1)[0] in EVIDENCE_DIRS:
                try:
                    data.decode("utf-8")
                except UnicodeDecodeError:
                    pass  # binary evidence is excluded from the legacy rewrite
                else:
                    continue
            _, in_content = secrets.scan_text(data.decode("utf-8", "surrogateescape"))
            findings.extend({"path": name, **row} for row in in_content)
        return findings

    def _check_secrets(self, allow_secrets: bool, snapshot: list[tuple[dict, Path | None]]) -> list[dict]:
        findings = self._secret_findings(snapshot)
        if not allow_secrets and any(row["class"] == secrets.TOKEN for row in findings):
            choice = (
                "publish with --allow-secrets and share only a copy produced by graph sanitize"
                if self.run.backend == "edn"
                else "publish with --allow-secrets and keep the archive private (Ladybug, dixson3/pim#119)"
            )
            raise MomoError(
                "secret-in-record",
                f"credential patterns matched in the run record. Start again with graph rerun, or {choice}.",
                findings=findings,
                remedies=["graph rerun", choice],
            )
        return findings

    def _sessions(self) -> dict:
        out: dict[str, Any] = {}
        for role in X.ROLES:
            rec = X._read(self.run.path / "sessions" / f"{role}.json")
            if rec:
                out[role] = {
                    "name": rec["session_name"],
                    "acpx_record_id": rec["native"].get("acpx_record_id"),
                    "acp_session_id": rec["native"].get("acp_session_id"),
                    "agent_session_id": rec["native"].get("agent_session_id"),
                    "receipt": f"file:sessions/{role}.json",
                }
        pj = self.run.path / "sessions" / "prompts.jsonl"
        out["prompts"] = {
            "dsn": "file:sessions/prompts.jsonl" if pj.is_file() else None,
            "count": len(pj.read_text().splitlines()) if pj.is_file() else 0,
        }
        out["controller_prompts"] = sorted(
            f"file:{p.relative_to(self.run.path).as_posix()}"
            for p in (self.run.path / "controller").glob("*/receipt.json")
        )
        return out

    def terminal_nodes(self) -> list[dict]:
        return [{"id": n["id"], **(n.get("props") or {})} for n in self.pl._nodes(RESULT_LABEL)]

    def publish(self, **kwargs):
        from .observer_control import publication

        with publication(self.run):
            return self._publish(**kwargs)

    @PB.read_scope()
    def _publish(
        self,
        *,
        terminal: str | None = None,
        reason: str | None = None,
        refuse_drift: bool = False,
        allow_secrets: bool = False,
        remote: str | None = None,
        ref: str | None = None,
        expected_commit: str | None = None,
    ) -> dict:
        secrets.refuse_input("publish", reason=reason)
        target = observer.request(
            remote,
            ref,
            expected_commit,
            workspace=self.workspace,
            refuse_drift=refuse_drift,
            terminal=terminal,
            allow_secrets=allow_secrets,
        )
        from .observer_control import check_generation

        with X._controller_lock(self.run):
            check_generation(self.run, self.control_generation)
            self.pl.control_generation = self.control_generation
            doc = X._controller_doc(self.run)
            X._reject_owner(self.run, doc)
            X.guard_dispatch(self.run, doc)
        if refuse_drift and self.workspace is None:
            raise MomoError(
                "usage", "--refuse-drift compares declared artifacts with a workspace: give --workspace"
            )
        if (self.run.path / RESULT_FILE).is_file():
            verified = self.verify_here()
            delivery = (verified["result_doc"] or {}).get("delivery")
            observer.match(target, delivery)
            if not verified["problems"]:
                (self.run.path / rewrites.STAGE).unlink(missing_ok=True)
            return {
                "existing": True,
                **({"delivery": delivery} if delivery else {}),
                "drift": self._stored_drift(),
                **verified,
                "absolute_paths": (verified["result_doc"] or {}).get("absolute_paths", []),
                "findings": (verified["result_doc"] or {}).get("findings", []),
            }
        ctl = X.Controller(self.pl, self.workspace or self.run.path, None, owner="momotron-publish")
        ctl.publishing = True
        ctl.acquire()  # no controller verb can claim while the run is being recorded
        try:
            ctl.beat("publishing")
            settled = ctl.settle()
            st = ctl.state()
            done = all(o["closed"] for o in st.values())
            if done:
                outcome = "completed"
            elif terminal == "exception":
                outcome = "exception"
            else:
                raise MomoError(
                    "run-not-terminal",
                    f"open owners {sorted(a for a, o in st.items() if not o['closed'])}; finish the run or "
                    "publish an explicit terminal exception (--terminal exception --reason …)",
                )
            stage = rewrites.RewriteStage(self.run.path)
            matcher = self._path_matcher(stage)
            prior = self.terminal_nodes()
            checks = observer.accepted_checks(ctl, st) if target else []
            accepted = {check["attempt"] for check in checks} if target else None
            # Verified delivery must also recheck live bytes on an interrupted publication.
            drift = self._stored_drift() if prior and not target else self._drift(accepted)
            if refuse_drift and drift and (not prior or target):
                raise MomoError(
                    "artifacts-drifted",
                    f"{len(drift)} declared artifact(s) changed in the workspace since they were accepted: "
                    f"{[d['path'] for d in drift]}. Nothing was published. Restore the accepted bytes, or "
                    "publish without --refuse-drift to record the report with the run.",
                    drift=drift,
                    remedies=["restore the accepted bytes", "publish without --refuse-drift"],
                )
            delivery = observer.verify_remote(self.workspace, remote, target) if target else None
            if prior:  # an interrupted publish: the terminal record stands, files must not change
                rec = prior[-1]
                idx = self.run.path / INDEX_REL
                if not idx.is_file() or _sha(idx) != rec["index_sha256"]:
                    raise MomoError("index-changed", "the artifact index changed since the terminal record")
                if delivery != json.loads(idx.read_bytes()).get("delivery"):
                    raise MomoError("publication-conflict", "retry with the original delivery options")
                with ctl._lease_guard():
                    observer.seal(self.run, None)
            else:
                planned = self._workspace_snapshot()
                findings = self._check_secrets(allow_secrets, planned)
                with ctl._lease_guard():
                    stage.save()  # keep discovered bases through an interruption or a later publish
                    observed = observer.quiesce(self.run, st, outcome, checks)
                snapshot = self._snapshot_workspace(planned)
                kept, exclusion, excluded = self._index_paths(snapshot)
                redactions = self._redact(stage, matcher, kept)
                files = self._index(kept)
                index = {
                    "schema": "momotron-artifact-index/1",
                    **({"delivery": delivery} if delivery else {}),
                    "run_id": self.run.run_id,
                    "files": files,
                    "redactions": redactions,
                    "findings": findings,
                    "absolute_paths": matcher.scan(self.run.path, (e["dsn"][5:] for e in files)),
                    "workspace": snapshot,
                    "exclusion": exclusion,
                    "excluded": excluded,
                    "drift": drift,
                }
                with ctl._lease_guard():
                    T._write_json(self.run.path / INDEX_REL, index)
                rec = {
                    "title": f"Result of run {self.run.run_id}",
                    "run_id": self.run.run_id,
                    "outcome": outcome,
                    "reason": reason,
                    "index": self.run.plan.reference(self.run.path / INDEX_REL),
                    "index_sha256": _sha(self.run.path / INDEX_REL),
                    "mount": self.pol.exec_mount()["name"],
                    "closed": sorted(a for a, o in st.items() if o["closed"]),
                    "open": sorted(a for a, o in st.items() if not o["closed"]),
                }
                with ctl._lease_guard():
                    observer.seal(self.run, observed)
                    ph = self.pl._h(self.pl.pns)
                    self.pl._call(
                        "node-create",
                        ph.node_create,
                        {
                            "kind": "task",
                            "by": P.MOMOTRON,
                            "label": [RESULT_LABEL],
                            "prop": [f"{k}={json.dumps(v)}" for k, v in rec.items()],
                        },
                    )
            _crash("after-terminal")
            ctl.beat("exporting")
            export = self._export()
            _crash("after-export")
            ctl.beat("verifying")
            report = verify(self.run.path, offline_pim=self.pl.pim, require_result=False)
            if report["problems"]:
                raise MomoError("archive-invalid", "the archive does not verify", problems=report["problems"])
            index = json.loads((self.run.path / INDEX_REL).read_text(encoding="utf-8"))
            absolute = [*(index.get("absolute_paths") or []), *matcher.scan(self.run.path, [GRAPH_FILE])]
            result = {
                "format": RESULT_FORMAT,
                **({"delivery": delivery} if delivery else {}),
                "version": RESULT_VERSION,
                "plan": self.run.plan.name,
                "run_id": self.run.run_id,
                "outcome": rec["outcome"],
                "reason": rec.get("reason"),
                "graph": {
                    "dsn": f"file:{GRAPH_FILE}",
                    "sha256": _sha(self.run.path / GRAPH_FILE),
                    "head": export["head"],
                    "store_id": export["store_id"],
                    "journal_id": export["journal_id"],
                    "commands": export["commands"],
                    # whether the archive holds every command from genesis: an EDN store that
                    # was compressed exports its snapshot and only the commands after it
                    "snapshot_seq": export.get("snapshot_seq"),
                    "from_genesis": export.get("snapshot_seq") is None,
                },
                "store": {
                    "dsn": f"file:{G.STORE_DIRNAME}",  # relative to the run directory
                    "backend": self.run.backend,
                    "store_uuid": self.run.meta["store"]["store_uuid"],
                    "retained": True,
                },
                "index": {"dsn": f"file:{INDEX_REL}", "sha256": _sha(self.run.path / INDEX_REL)},
                "artifacts": [{"dsn": f["dsn"], "sha256": f["sha256"]} for f in index["files"]],
                "redactions": index["redactions"],
                "findings": index.get("findings", []),
                "absolute_paths": absolute,
                "sessions": self._sessions(),
                "terminal_node": rec.get("id"),
                "published_at": X._now(),
                "pim": self.run.meta.get("pim"),
            }
            if target:
                # Export can take time. Recheck Git and the workspace before the final guarded write.
                observer.verify_remote(self.workspace, remote, target)
                if self._drift(accepted):
                    raise MomoError("artifacts-drifted", "workspace artifacts changed during publication")
            with ctl._lease_guard():
                L.atomic_write(self.run.path / RESULT_FILE, (edn(result) + "\n").encode())  # last record
                stage.file.unlink(missing_ok=True)
                ctl.release("published")
            return {
                "result": "ok",
                "outcome": rec["outcome"],
                "result_file": str(self.run.path / RESULT_FILE),
                **({"delivery": delivery} if delivery else {}),
                "head": export["head"],
                "settled": settled,
                "redactions": len(index["redactions"]),
                "findings": result["findings"],
                "absolute_paths": absolute,
                "artifacts": len(result["artifacts"]),
                # an index written before the exclusion rules existed has neither key
                "exclusion": index.get("exclusion"),
                "excluded": dict(sorted(Counter(e["rule"] for e in index.get("excluded") or []).items())),
                # None: no workspace was given, or the index predates the drift report
                "drift": index.get("drift"),
            }
        except BaseException:
            ctl.release("publish-failed")
            raise

    def _export(self) -> dict:
        """Export the journal to graph.edn at the recorded terminal head (resumable). The
        terminal head is the head the first export captures; a later export of the same publish
        that finds another head is refused."""
        partial = self.run.path / "graph.partial.edn"
        partial.unlink(missing_ok=True)
        out = _transfer(
            self.pl.pim, "export", partial, self.run.backend, self.run.store_dir, self.run.plan.name
        )
        state_f = self.run.path / ARCHIVE_FILE
        state = X._read(state_f)
        if state and state["head"] != out["head"]:
            partial.unlink(missing_ok=True)
            raise MomoError(
                "head-moved",
                f"the store moved past the recorded terminal head {state['head']} (now {out['head']})",
            )
        if not state:
            state = {"head": out["head"], "store_id": out["store_id"], "journal_id": out["journal_id"]}
            T._write_json(state_f, {**state, "recorded_at": X._now()})
        os.replace(partial, self.run.path / GRAPH_FILE)
        return {**out, "head": state["head"]}

    def verify_here(self) -> dict:
        return verify(self.run.path, offline_pim=self.pl.pim)


# ------------------------------------------------------------------- verification


def _invalid_reference(dsn: Any) -> MomoError:
    return MomoError(
        "archive-invalid",
        f"unsafe archive reference {dsn!r}",
        problems=[{"dsn": dsn, "problem": "unsafe-reference"}],
    )


def _relative_file(dsn: str) -> Path:
    if not isinstance(dsn, str) or not dsn.startswith("file:"):
        raise _invalid_reference(dsn)
    value = dsn.removeprefix("file:")
    relative = Path(value)
    if (
        not relative.parts
        or relative.is_absolute()
        or ".." in relative.parts
        or "\\" in value
        or re.match(r"^[A-Za-z]:", value)
        or any(ord(c) < 32 for c in value)
    ):
        raise _invalid_reference(dsn)
    return relative


def _resolve(base: Path, dsn: str) -> Path:
    relative = _relative_file(dsn)
    try:
        path = (base / relative).resolve()
    except (OSError, RuntimeError, ValueError) as exc:
        raise _invalid_reference(dsn) from exc
    if not path.is_relative_to(base):
        raise _invalid_reference(dsn)
    return path


def _archive_layout(run_dir: Path) -> tuple[dict, str, tuple[str, str]]:
    """Read the origin identity and the relative run prefix recorded by the store DSN."""
    try:
        meta = G.read_run_meta(run_dir)
        run_id, dsn = meta["run_id"], meta["store"]["dsn"]
        backend = G.dsn_backend(dsn)
        store = _relative_file("file:" + dsn.partition(":")[2])
    except (MomoError, KeyError, TypeError) as exc:
        raise MomoError("archive-invalid", "invalid store identity in run.json") from exc
    if not isinstance(run_id, str) or not G._safe_run_id(run_id):
        raise MomoError("archive-invalid", "invalid run ID in run.json")
    if not isinstance(meta.get("plan_name"), str) or not meta["plan_name"]:
        raise MomoError("archive-invalid", "missing plan identity in run.json")
    prefix = (store.parts[0], run_id)
    expected = G.BACKENDS[backend].store_path(Path(*prefix) / G.STORE_DIRNAME)
    if prefix[0] not in ("run", "runs") or dsn != f"{backend}:{expected.as_posix()}":
        raise MomoError("archive-invalid", "store reference does not identify the archived run")
    return meta, backend, prefix


def archive_backend(run_dir: Path, res: dict | None, pim: Any = None) -> str:
    """The store backend of a published run: ``store.backend`` of its result.edn (a result
    without the field was published before EDN run stores existed and reads as ``ladybug``).
    It must agree with the store DSN in ``run.json`` (``archive-invalid`` otherwise). With
    ``pim`` the binding must serve that backend before the graph is opened or a store created. Before
    result.edn exists (during publish) the backend is the run's."""
    meta, recorded, _ = _archive_layout(run_dir)
    if pim is not None:
        G.require_capabilities(pim, recorded)
    if res is None:
        return recorded
    store = res.get("store")
    if (
        not isinstance(store, dict)
        or res.get("run_id") != meta["run_id"]
        or res.get("plan") != meta["plan_name"]
        or store.get("store_uuid") != meta["store"].get("store_uuid")
    ):
        raise MomoError("archive-invalid", "result.edn and run.json name different runs or stores")
    store_ref = store.get("dsn", "file:store")
    if store_ref != "file:store":
        raise _invalid_reference(store_ref)
    named = store.get("backend") or "ladybug"
    if named != recorded:
        raise MomoError(
            "archive-invalid",
            f"result.edn names a {named} store, but run.json records a {recorded} store",
            problems=[{"dsn": f"file:{RESULT_FILE}", "problem": "backend-mismatch"}],
        )
    return named


def is_sanitized_archive(run_dir: Path) -> bool:
    return (run_dir / GRAPH_SANITIZED_FILE).is_file() and not (run_dir / RESULT_FILE).is_file()


def _manifest_problems(run_dir: Path) -> list[dict]:
    from . import okf_pins

    dsn = "file:inputs/manifest.json"
    manifest = _resolve(run_dir, dsn)
    if not manifest.is_file():
        return [{"dsn": dsn, "problem": "missing"}]
    try:
        okf_pins.verify(run_dir)
    except MomoError as error:
        return [{"dsn": dsn, "problem": error.code}]
    return []


def _artifact_inventory(entries: list[dict]) -> dict[str, str]:
    if not isinstance(entries, list):
        raise MomoError("archive-invalid", "an archive inventory must be a list")
    inventory = {}
    for entry in entries:
        if not isinstance(entry, dict) or not isinstance(entry.get("sha256"), str):
            raise MomoError("archive-invalid", "an archive inventory entry must contain a digest")
        dsn = entry.get("dsn")
        if not isinstance(dsn, str):
            raise _invalid_reference(dsn)
        _relative_file(dsn)
        if dsn in inventory:
            raise MomoError("archive-invalid", f"duplicate archive entry {dsn}")
        inventory[dsn] = entry["sha256"]
    return inventory


def _result_entries(result: dict) -> list[dict]:
    graph, index, artifacts = result.get("graph"), result.get("index"), result.get("artifacts")
    if (
        not isinstance(graph, dict)
        or graph.get("dsn") != f"file:{GRAPH_FILE}"
        or not isinstance(index, dict)
        or index.get("dsn") != f"file:{INDEX_REL}"
        or not isinstance(artifacts, list)
    ):
        raise MomoError(
            "archive-invalid", "result.edn must identify the run-local graph, index and artifacts"
        )
    entries = [*artifacts, index, graph]
    _artifact_inventory(entries)
    return entries


def verify(run_dir: Path, *, offline_pim: Any = None, require_result: bool = True) -> dict:
    """Offline verification of a published run directory or its sanitized copy."""
    run_dir = Path(run_dir).resolve()
    if require_result and is_sanitized_archive(run_dir):
        from . import graph_sanitize

        return graph_sanitize.verify(run_dir)
    entries: list[dict] = []
    rf = _resolve(run_dir, f"file:{RESULT_FILE}")
    res = read_edn(rf.read_text(encoding="utf-8")) if rf.is_file() else None
    if res is None and require_result:
        raise MomoError("archive-unpublished", f"{rf} does not exist (the run was not published)")
    if res is not None and not isinstance(res, dict):
        raise MomoError("archive-invalid", "result.edn must contain a record")
    archive_backend(run_dir, res, offline_pim)
    problems = _manifest_problems(run_dir)
    manifest_ok = not problems
    if res is not None:
        entries = _result_entries(res)
    index_dsn = f"file:{INDEX_REL}"
    index_file = _resolve(run_dir, index_dsn)
    try:
        index = json.loads(index_file.read_text(encoding="utf-8"))
        inventory = _artifact_inventory(index["files"])
        if res is None:
            entries = index["files"]
        elif inventory != _artifact_inventory(res["artifacts"]):
            problems.append({"dsn": index_dsn, "problem": "inventory-mismatch"})
        elif index.get("delivery") != res.get("delivery"):
            problems.append({"dsn": index_dsn, "problem": "delivery-mismatch"})
    except (OSError, ValueError, KeyError, TypeError) as e:
        if res is None:
            raise MomoError(
                "archive-invalid",
                f"the artifact index {run_dir / INDEX_REL} cannot be read: {e}",
                problems=[{"dsn": f"file:{INDEX_REL}", "problem": "unreadable"}],
            ) from None
        index = {}
        if index_file.is_file():
            problems.append({"dsn": index_dsn, "problem": "unreadable"})
    for e in entries:
        f = _resolve(run_dir, e["dsn"])
        if not f.is_file():
            problems.append({"dsn": e["dsn"], "problem": "missing"})
        elif _sha(f) != e["sha256"]:
            problems.append(
                {"dsn": e["dsn"], "problem": "digest-mismatch", "expected": e["sha256"], "observed": _sha(f)}
            )
    traced = None
    graph_dsn = f"file:{GRAPH_FILE}"
    graph = _resolve(run_dir, graph_dsn)
    graph_ok = graph.is_file() and not any(p["dsn"] in (graph_dsn, index_dsn) for p in problems)
    if offline_pim is not None and manifest_ok and graph_ok:
        traced = trace(offline_pim, f"offline:{graph}", run_dir, index=index)
        if index.get("delivery") and not any(
            node.get("outcome") == "completed" and node.get("index_sha256") == _sha(index_file)
            for node in traced["result_nodes"]
        ):
            problems.append({"dsn": index_dsn, "problem": "terminal-index-mismatch"})
        for ep in traced["epics"]:
            for hk in ep["hooks"]:
                ev = hk.get("evidence")
                if ev and not ev["ok"]:
                    problems.append({"dsn": ev["target"], "problem": ev["problem"], "owner": ep["owner"]})
    return {
        "result": "ok" if not problems else "failed",
        "problems": problems,
        "trace": traced,
        "result_doc": res,
    }


def _archived_evidence(run_dir: Path, prefix: tuple[str, str], target: str) -> tuple[Path, str, str]:
    dsn, _, digest = target.rpartition("#sha256=")
    relative = _relative_file(dsn)
    if len(relative.parts) < 3 or relative.parts[:2] != prefix or not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise _invalid_reference(target)
    path = _resolve(run_dir, f"file:{Path(*relative.parts[2:]).as_posix()}")
    return path, relative.as_posix(), digest


@PB.read_scope()
def trace(pim: Any, store_uri: str, run_dir: Path, *, source: Any = None, index: dict | None = None) -> dict:
    """Provenance of every epic of the executing mount: close → guard seal → hook invocation run →
    accepted attempts → checked evidence file (digest re-hashed). Read-only; works on
    ``offline:`` exports and on live (restored) stores alike."""
    run_dir = Path(run_dir).resolve()
    meta, _, run_prefix = _archive_layout(run_dir)
    try:
        manifest = json.loads(_resolve(run_dir, "file:inputs/manifest.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError("unreadable archive manifest") from exc
    plan_ns, pns = meta["plan"]["namespace"], manifest["planning"]["namespace"]
    rewritten = rewrites.indexed_rewrites(run_dir, index)
    handles: dict[str | None, Any] = {}

    def h(ns: str | None) -> Any:
        if ns not in handles:
            handles[ns] = G.pim_handle(pim, store_uri, ns, run_dir, source=source)
        return handles[ns]

    try:
        mounts = [n.get("props") or {} for n in h(pns).node_list({"label": [Y.MOUNT_LABEL]})["nodes"]]
        mount = max(mounts, key=lambda m: int(m["n"]))["name"] if mounts else G.PLAN_MOUNT
        results = [n.get("props") or {} for n in h(pns).node_list({"label": [RESULT_LABEL]})["nodes"]]
        epics = []
        for n in h(plan_ns).node_list()["nodes"]:
            alias = next(
                (lb.split("#", 1)[1] for lb in n.get("labels") or [] if lb.startswith(f"pim-alias:{mount}#")),
                None,
            )
            if alias is None or n.get("kind") != "epic":
                continue
            node = h(plan_ns).node_show({"id": n["id"]})["node"]
            gs = h(plan_ns).guard_show(n["id"])
            refs = {
                r.get("role"): r.get("target") for r in h(plan_ns).ref_list({"node": n["id"]}).get("refs", [])
            }
            hooks = []
            for hk in gs.get("hooks") or []:
                pid = Y.HOOKS.get(hk["hook"])
                pns_ = manifest["processes"][pid]["namespace"] if pid in manifest["processes"] else None
                for r in hk.get("runs") or []:
                    item: dict[str, Any] = {
                        "hook": hk["hook"],
                        "status": hk.get("status"),
                        "run": r["run"],
                        "invocation_attempt": r.get("attempt"),
                        "outcome": r.get("outcome"),
                        "satisfies": r.get("satisfies"),
                    }
                    if pns_:
                        ph = h(pns_)
                        item["binding_owner"] = ph.invocation_caller(r["run"])["binding"]["owner"]
                        show = ph.run("run", {"op": "show", "target": r["run"]})
                        item["attempts"] = [
                            {"element": o["element"], "attempt": a["attempt"]}
                            for o in show["occurrences"]
                            if o.get("kind") == "task"
                            for a in o.get("attempts") or []
                            if a.get("status") == "succeeded"
                        ]
                    target = refs.get(f"{hk['hook']}:{r['run']}")
                    if target:
                        path, relative, want = _archived_evidence(run_dir, run_prefix, target)
                        tracked = rewritten.get(path)
                        actual = _sha(path) if path.is_file() else None
                        changed = bool(tracked and tracked == (want, actual) and actual != want)
                        ok = actual == want or changed
                        item["evidence"] = {
                            "target": target,
                            "path": relative,
                            "sha256": want,
                            "ok": ok,
                            **({"rewritten": True} if changed else {}),
                            "problem": None
                            if ok
                            else ("missing" if not path.is_file() else "digest-mismatch"),
                        }
                    hooks.append(item)
            epics.append(
                {
                    "owner": alias,
                    "closed": node.get("effective_status") == "closed",
                    "seal": (gs.get("seals") or [None])[-1],
                    "generation": gs.get("generation"),
                    "hooks": hooks,
                }
            )
        return {
            "store": store_uri,
            "mount": mount,
            "result_nodes": results,
            "epics": sorted(epics, key=lambda e: e["owner"]),
        }
    finally:
        handles.clear()


def inspect(run_dir: Path, pim: Any) -> dict:
    """Offline inspection of a (moved) run directory: verification plus provenance."""
    rep = verify(Path(run_dir), offline_pim=pim)
    if rep.get("sanitized"):
        return {**rep, "run_dir": str(Path(run_dir).resolve())}
    res = rep["result_doc"] or {}
    return {
        "result": rep["result"],
        "run_dir": str(Path(run_dir).resolve()),
        "outcome": res.get("outcome"),
        "graph": res.get("graph"),
        "sessions": res.get("sessions"),
        "problems": rep["problems"],
        "provenance": rep["trace"],
    }


def restore(run_dir: Path, dest: Path, pim: Any) -> dict:
    """Fork the export to a fresh writable store and answer its provenance queries.
    A restored Ladybug store gets a fresh owner that is stopped afterwards."""
    run_dir, dest = Path(run_dir).resolve(), Path(dest).resolve()
    rep = verify(run_dir, offline_pim=pim)
    if rep.get("sanitized"):
        raise MomoError("sanitized-archive", "a sanitized archive cannot be restored")
    if rep["problems"]:
        raise MomoError("archive-invalid", "the archive does not verify", problems=rep["problems"])
    meta, backend, _ = _archive_layout(run_dir)
    b = G.BACKENDS[backend]
    store = dest / G.STORE_DIRNAME
    if store.exists() or store.is_symlink():
        raise MomoError("store-exists", f"{store} already exists")
    dest.mkdir(parents=True, exist_ok=True)
    if backend == "edn":
        store.mkdir()  # pim creates the store file, not its directory
    imp = _transfer(pim, "fork", run_dir / GRAPH_FILE, backend, store, meta["plan_name"])
    with G.open_store(pim, None, store, backend=backend, cwd=run_dir) as source:
        traced = trace(pim, b.uri(store), run_dir, source=source)
    return {"result": "ok", "store": str(store), "backend": backend, "import": imp, "provenance": traced}


def scratch_dir() -> Path:
    return Path(tempfile.mkdtemp(prefix="momotron-restore-"))
