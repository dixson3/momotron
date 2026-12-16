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
5. **Export.** The full journal is exported (``pim graph export``; the binding has no export
   verb, so the installed CLI is used after checking it serves the binding's manifest) to
   ``graph.edn`` at a head recorded in ``archive.json``. An interrupted publish exports again and
   must reach the same terminal head (``head-moved`` otherwise).
6. **Verify, then publish.** Every indexed file, the export and the graph's evidence refs are
   verified; ``result.edn`` is written atomically **last**. Its ``file:`` DSNs resolve against
   its own directory (the run directory); the live store is kept.

``verify`` and ``inspect`` work offline (``offline:graph.edn``, read-only, no owner).
``restore`` imports the export into a fresh store (``graph import --fork``: a new identity that
can serve next to the original) and answers the same provenance queries.
"""

from __future__ import annotations

import fnmatch
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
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
from . import graph_tools as T
from . import ledger as L
from . import pim_backend as PB
from .errors import MomoError

RESULT_FILE, GRAPH_FILE, ARCHIVE_FILE = "result.edn", "graph.edn", "archive.json"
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
    rewrites.STAGE,
}
EVIDENCE_DIRS = ("attempts", "controller", "sessions", "artifacts")
# -- what the artifact index lists ------------------------------------------------------------
# A record file is one the published record names or verification reads. A named file is a
# record file the record identifies by path: a pinned input, or a listed snapshot copy.
RECORD_DIRS = ("attempts", "sessions", "controller", "artifacts")
RECORD_TOP = ("run.json", GRAPH_FILE, RESULT_FILE, ARCHIVE_FILE, INDEX_REL)
_REVISION_INPUT = re.compile(r"^inputs/revisions/[0-9a-f]{64}\.edn$")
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
    out = {"inputs/manifest.json", "inputs/tools/registry.json"}
    for key in ("plan", "planning"):
        if (m.get(key) or {}).get("file"):
            out.add(f"inputs/{m[key]['file']}")
    for pid, proc in (m.get("processes") or {}).items():
        base = proc.get("dir") or f"processes/{pid}"
        out |= {f"inputs/{base}/{name}" for name in proc.get("files") or {}}
    for tool in ((m.get("bundled_tools") or {}).get("tools") or {}).values():
        if tool.get("script"):
            out.add(f"inputs/tools/{tool['script']}")
    for g in m.get("guidance") or []:
        if g.get("file"):
            out.add(f"inputs/{g['file']}")
    return out


def is_record_file(key: str, pinned: set[str]) -> bool:
    return (
        key in RECORD_TOP
        or key in pinned
        or bool(_REVISION_INPUT.match(key))
        or key.split("/", 1)[0] in RECORD_DIRS
    )


def _git(cwd: Path, *args: str, stdin: str | None = None) -> subprocess.CompletedProcess | None:
    """Run git in ``cwd`` for the ignore check; None when there is no git executable. Variables
    that point git at another repository are dropped, so the run directory's own is consulted."""
    env = {k: v for k, v in os.environ.items() if k not in _GIT_ENV_DROP}
    try:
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

    if check([str(run_dir), str(run_dir / "run.json")]):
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


SECRETS = (
    ("github-token", re.compile(r"\b(?:ghp|gho|ghs|ghu|github_pat)_[A-Za-z0-9_]{20,}")),
    ("openai-key", re.compile(r"\bsk-[A-Za-z0-9_-]{20,}")),
    ("anthropic-key", re.compile(r"\bsk-ant-[A-Za-z0-9_-]{20,}")),
    ("aws-access-key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("slack-token", re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}")),
    (
        "private-key",
        re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----"),
    ),
    (
        "assigned-secret",
        re.compile(r"(?i)\b(?:api[_-]?key|access[_-]?token|secret|password)\b\s*[:=]\s*[\"']?[^\s\"']{8,}"),
    ),
)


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
        if tok.startswith('"'):
            return json.loads(tok)
        return json.loads(tok)

    out = val(nxt())
    if text[pos:].strip():
        raise MomoError("archive-invalid", "result.edn: trailing data")
    return out


# ------------------------------------------------------------------------- pim CLI


def pim_cli(pim: Any) -> str:
    """The installed ``pim`` CLI, accepted only if it serves the binding's manifest (export and
    import have no binding verb)."""
    exe = shutil.which("pim")
    if exe is None:
        raise MomoError("pim-cli-missing", "graph export/import need the installed `pim` CLI on PATH")
    p = subprocess.run([exe, "--json", "capabilities"], capture_output=True, text=True, timeout=60)
    try:
        cli = json.loads(p.stdout)["data"]["sha256"]
    except (ValueError, KeyError, TypeError):
        raise MomoError("pim-cli-mismatch", f"`{exe} capabilities` failed: {p.stderr[-300:]}") from None
    want = pim.capabilities().get("sha256")
    if cli != want:
        raise MomoError(
            "pim-cli-mismatch", f"{exe} serves manifest {cli}, the binding {want}", cli=cli, binding=want
        )
    return exe


def file_dsn(path: Path) -> str:
    """A pim file DSN for an absolute path (spaces and reserved characters percent-encoded)."""
    return "file:" + urllib.parse.quote(str(Path(path).resolve()), safe="/")


def _cli(
    exe: str,
    *args: str,
    cwd: Path | None = None,
    edn_store: Path | None = None,
    plan: str | None = None,
) -> dict:
    """One ``pim`` CLI command. With ``edn_store`` (the file of the EDN run store the command
    reads or creates) the store errors are reported as from a binding call: a lock timeout is
    retried within the same budget, then ``store-busy``; ``store-defective``;
    ``store-write-unknown``."""
    op = " ".join(a for a in args if not a.startswith("--") and ":" not in a)
    budget, began = PB.store_busy_budget_ms(), time.monotonic()
    while True:
        elapsed = (time.monotonic() - began) * 1000
        env = None
        if edn_store is not None:
            env = {**os.environ, "PIM_EDN_LOCK_TIMEOUT_MS": str(PB.lock_wait_ms(budget - elapsed))}
        p = subprocess.run(
            [exe, "--json", *args], capture_output=True, text=True, timeout=600, cwd=cwd, env=env
        )
        try:
            reply = json.loads(p.stdout)
        except ValueError:
            raise MomoError("pim-cli-failed", f"pim {' '.join(args)}: {p.stderr[-400:]}") from None
        if reply.get("ok"):
            return reply["data"]
        error = reply.get("error") or {}
        if edn_store is not None:
            elapsed = (time.monotonic() - began) * 1000
            if error.get("code") == "db_busy" and elapsed < budget:
                time.sleep(0.02)
                continue
            err = PB.edn_store_error(
                error.get("code"),
                str(error.get("message") or ""),
                edn_store,
                f"pim {op}",
                plan=plan,
                waited_ms=int(elapsed),
            )
            if err is not None:
                raise err
        raise MomoError("pim-cli-failed", f"pim {' '.join(args)}: {error}", pim=error)


# --------------------------------------------------------------------- redaction


def _redact_text(text: str) -> tuple[str, dict[str, int]]:
    found = {}
    for kind, rx in SECRETS:
        text, count = rx.subn(f"[REDACTED:{kind}]", text)
        if count:
            found[kind] = count
    return text, found


# ------------------------------------------------------------------------ publish


class Recorder:
    """Publish one run of a plan (the live store is open through the planner)."""

    def __init__(self, pl: P.Planner, workspace: Path | None = None):
        self.pl, self.run = pl, pl.run
        self.workspace_hint = Path(workspace) if workspace else None
        self.workspace = self.workspace_hint.resolve() if self.workspace_hint else None
        self.pol = Y.Policy(pl)

    def _path_matcher(self, stage: rewrites.RewriteStage) -> paths.PathMatcher:
        run = self.run.path
        fixed = paths.run_bases(self.run.plan.path, run)
        for name, value in fixed.items():
            paths.add_base(stage.bases, name, value)
        given = self.run.plan.given_path
        paths.add_base(stage.bases, "plan", given)
        paths.add_base(stage.bases, "run", given / "runs" / self.run.run_id)
        if given.parent.name == "plans" and given.parents[1].name == ".momotron":
            paths.add_base(stage.bases, "project", given.parents[2])
        paths.add_base(stage.bases, "home", Path.home())

        project = fixed["project"]
        paths.add_base(stage.bases, "workspace", self.workspace_hint, outside=project)
        paths.add_base(stage.bases, "workspace", self.workspace, outside=project)
        for directory, pattern in (
            ("attempts", "*/packet.json"),
            ("controller", "*/packet.json"),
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
                verbs = doc.get("verbs")
                for argv in verbs.values() if isinstance(verbs, dict) else ():
                    if isinstance(argv, list) and argv and isinstance(argv[0], str):
                        paths.add_base(stage.bases, "python", argv[0])
        return paths.PathMatcher(stage.bases)

    def _redact(self, stage: rewrites.RewriteStage, matcher: paths.PathMatcher) -> list[dict]:
        run = self.run.path
        for d in EVIDENCE_DIRS:
            for f in sorted((run / d).rglob("*")):
                if not f.is_file() or f == run / INDEX_REL:
                    continue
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
            packet = rewrites.live_packet(self.run.path, pending.with_name("packet.json")) or {}
            workspace = packet.get("workspace") or self.workspace
            if not workspace:
                return None
            root = Path(workspace).resolve()
            full = (root / path).resolve()
            if not full.is_relative_to(root):
                return None
            path = full.relative_to(root)
        return path.as_posix() if path.parts else None

    def _snapshot_workspace(self) -> list[dict]:
        """Copy worker artifacts that accepted results reference into artifacts/workspace/."""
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
                if dest.is_file() and rewrites.evidence_digest(self.run.path, dest) == digest:
                    out.append({**entry, "copied": f"artifacts/workspace/{rel}"})
                    continue
                src = (self.workspace / rel) if self.workspace else None
                if src is not None and src.is_file() and _sha(src) == digest:
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(src, dest)
                    out.append({**entry, "copied": f"artifacts/workspace/{rel}"})
                else:
                    out.append({**entry, "copied": None, "note": "changed or missing in the workspace"})
        return out

    def _index(self, snapshot: list[dict]) -> tuple[list[dict], dict, list[dict]]:
        """The files the published record lists, the exclusion rules applied and the files left
        out, each with its rule. Checked in this order: ``cache`` (never a named file),
        ``unpinned-input`` (under inputs/ and not pinned), ``git-ignored``. A record file Git
        ignores is not dropped: the publish is refused (``evidence-ignored``), since a clone
        would lack a file the record depends on."""
        run = self.run.path
        pinned = pinned_inputs(run)
        named = pinned | {e["copied"] for e in snapshot if e.get("copied")}
        kept, excluded = [], []
        for f in sorted(run.rglob("*")):
            rel = f.relative_to(run)
            key = rel.as_posix()
            if not f.is_file() or rel.parts[0] in EXCLUDE_TOP or key == INDEX_REL:
                continue
            if key not in named and is_cache(rel):
                excluded.append({"path": key, "rule": "cache"})
            elif rel.parts[0] == "inputs" and not is_record_file(key, pinned):
                excluded.append({"path": key, "rule": "unpinned-input"})
            else:
                kept.append(key)
        # files publish writes later are record files too: an ignore rule for them is refused
        case, ignored = git_ignored(run, sorted({*kept, *RECORD_TOP}))
        refused = sorted(k for k in ignored if is_record_file(k, pinned))
        if refused:
            why = git_ignore_sources(run, refused)
            raise MomoError(
                "evidence-ignored",
                f"Git ignores {len(refused)} file(s) the published record depends on, so a clone would "
                "not verify. Nothing was published. Change the ignore rule, or track the file(s) with "
                "`git add -f`, then publish again.",
                files=[{"path": k, **why.get(k, {})} for k in refused],
                remedies=["change the ignore rule", "git add -f <file>"],
            )
        excluded += [{"path": k, "rule": "git-ignored"} for k in sorted(ignored)]
        files = [
            {"dsn": f"file:{k}", "sha256": _sha(run / k), "bytes": (run / k).stat().st_size}
            for k in kept
            if k not in ignored
        ]
        rules = ["cache", "unpinned-input", *(["git-ignored"] if case == "consulted" else [])]
        return files, {"rules": rules, "git": case}, sorted(excluded, key=lambda e: e["path"])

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

    def publish(self, *, terminal: str | None = None, reason: str | None = None) -> dict:
        busy = X.active_prompt(self.run)
        if busy:
            raise MomoError("controller-busy", f"controller prompt {busy['prompt_id']} is still running")
        if (self.run.path / RESULT_FILE).is_file():
            verified = self.verify_here()
            if not verified["problems"]:
                (self.run.path / rewrites.STAGE).unlink(missing_ok=True)
            return {
                "existing": True,
                **verified,
                "absolute_paths": (verified["result_doc"] or {}).get("absolute_paths", []),
            }
        ctl = X.Controller(self.pl, self.workspace or self.run.path, None, owner="momotron-publish")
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
            if prior:  # an interrupted publish: the terminal record stands, files must not change
                rec = prior[-1]
                idx = self.run.path / INDEX_REL
                if not idx.is_file() or _sha(idx) != rec["index_sha256"]:
                    raise MomoError("index-changed", "the artifact index changed since the terminal record")
            else:
                stage.save()  # keep discovered bases through an interruption or a later publish
                snapshot = self._snapshot_workspace()  # copies first, so they are redacted too
                redactions = self._redact(stage, matcher)
                files, exclusion, excluded = self._index(snapshot)
                index = {
                    "schema": "momotron-artifact-index/1",
                    "run_id": self.run.run_id,
                    "files": files,
                    "redactions": redactions,
                    "absolute_paths": matcher.scan(self.run.path, (e["dsn"][5:] for e in files)),
                    "workspace": snapshot,
                    "exclusion": exclusion,
                    "excluded": excluded,
                }
                T._write_json(self.run.path / INDEX_REL, index)
                rec = {
                    "title": f"Result of run {self.run.run_id}",
                    "run_id": self.run.run_id,
                    "outcome": outcome,
                    "reason": reason,
                    "index": f"file:runs/{self.run.run_id}/{INDEX_REL}",
                    "index_sha256": _sha(self.run.path / INDEX_REL),
                    "mount": self.pol.exec_mount()["name"],
                    "closed": sorted(a for a, o in st.items() if o["closed"]),
                    "open": sorted(a for a, o in st.items() if not o["closed"]),
                }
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
                "absolute_paths": absolute,
                "sessions": self._sessions(),
                "terminal_node": rec.get("id"),
                "published_at": X._now(),
                "pim": self.run.meta.get("pim"),
            }
            L.atomic_write(self.run.path / RESULT_FILE, (edn(result) + "\n").encode())  # last record
            stage.file.unlink(missing_ok=True)
            ctl.release("published")
            return {
                "result": "ok",
                "outcome": rec["outcome"],
                "result_file": str(self.run.path / RESULT_FILE),
                "head": export["head"],
                "settled": settled,
                "redactions": len(index["redactions"]),
                "absolute_paths": absolute,
                "artifacts": len(result["artifacts"]),
                # an index written before the exclusion rules existed has neither key
                "exclusion": index.get("exclusion"),
                "excluded": dict(sorted(Counter(e["rule"] for e in index.get("excluded") or []).items())),
            }
        except BaseException:
            ctl.release("publish-failed")
            raise

    def _export(self) -> dict:
        """Export the journal to graph.edn at the recorded terminal head (resumable). The
        terminal head is the head the first export captures; a later export of the same publish
        that finds another head is refused."""
        exe = pim_cli(self.pl.pim)
        partial = self.run.path / "graph.partial.edn"
        partial.unlink(missing_ok=True)
        out = _cli(
            exe,
            "--store",
            G.BACKENDS[self.run.backend].uri(self.run.store_dir),
            "graph",
            "export",
            file_dsn(partial),
            edn_store=_edn_store(self.run.backend, self.run.store_dir),
            plan=self.run.plan.name,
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


def _resolve(base: Path, dsn: str) -> Path:
    if not dsn.startswith("file:"):
        raise MomoError("archive-invalid", f"not a file DSN: {dsn}")
    return (base / dsn[len("file:") :].split("#", 1)[0]).resolve()


def _edn_store(backend: str, store_dir: Path) -> Path | None:
    """The store file the pim CLI works on, for an EDN store (None for Ladybug)."""
    return store_dir / G.EDN_STORE_FILE if backend == "edn" else None


def archive_backend(run_dir: Path, res: dict | None, pim: Any = None) -> str:
    """The store backend of a published run: ``store.backend`` of its result.edn (a result
    without the field was published before EDN run stores existed and reads as ``ladybug``).
    It must agree with the store DSN in ``run.json`` (``archive-invalid`` otherwise). With
    ``pim`` the binding must serve that backend (``pim-capabilities-unsupported``), checked by
    :func:`graph_layout.run_backend` before the archive is read or a store created. Before
    result.edn exists (during publish) the backend is the run's."""
    if pim is not None:
        recorded = G.run_backend(pim, run_dir)
    else:
        recorded = G.Run(G.PlanDir(run_dir.parents[1]), run_dir.name).backend
    if res is None:
        return recorded
    named = (res.get("store") or {}).get("backend") or "ladybug"
    if named != recorded:
        raise MomoError(
            "archive-invalid",
            f"result.edn names a {named} store, but run.json records a {recorded} store",
            problems=[{"dsn": f"file:{RESULT_FILE}", "problem": "backend-mismatch"}],
        )
    return named


def verify(run_dir: Path, *, offline_pim: Any = None, require_result: bool = True) -> dict:
    """Offline verification of a published run directory: every artifact digest, the export,
    and every evidence ref in the graph (read through ``offline:graph.edn``, no owner)."""
    run_dir = Path(run_dir).resolve()
    problems: list[dict] = []
    entries: list[dict] = []
    rf = run_dir / RESULT_FILE
    res = read_edn(rf.read_text(encoding="utf-8")) if rf.is_file() else None
    if offline_pim is not None:
        archive_backend(run_dir, res, offline_pim)  # the gate, before the archive is read
    if res is not None:
        entries = [
            *res["artifacts"],
            res["index"],
            {"dsn": res["graph"]["dsn"], "sha256": res["graph"]["sha256"]},
        ]
    elif require_result:
        raise MomoError("archive-unpublished", f"{rf} does not exist (the run was not published)")
    try:
        index = json.loads((run_dir / INDEX_REL).read_text(encoding="utf-8"))
        if res is None:
            entries = index["files"]
    except (OSError, ValueError, KeyError, TypeError) as e:
        if res is None:
            raise MomoError(
                "archive-invalid",
                f"the artifact index {run_dir / INDEX_REL} cannot be read: {e}",
                problems=[{"dsn": f"file:{INDEX_REL}", "problem": "unreadable"}],
            ) from None
        index = {}  # the indexed digest check below reports the missing or altered index
    for e in entries:
        f = _resolve(run_dir, e["dsn"])
        if not f.is_file():
            problems.append({"dsn": e["dsn"], "problem": "missing"})
        elif _sha(f) != e["sha256"]:
            problems.append(
                {"dsn": e["dsn"], "problem": "digest-mismatch", "expected": e["sha256"], "observed": _sha(f)}
            )
    traced = None
    if offline_pim is not None and (run_dir / GRAPH_FILE).is_file():
        traced = trace(offline_pim, f"offline:{run_dir / GRAPH_FILE}", run_dir, index=index)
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


def _ns_handle(pim: Any, uri: str, ns: str | None, cwd: Path) -> Any:
    return G.pim_handle(pim, uri, ns, cwd)


def trace(pim: Any, store_uri: str, run_dir: Path, *, index: dict | None = None) -> dict:
    """Provenance of every epic of the executing mount: close → guard seal → hook invocation run →
    accepted attempts → checked evidence file (digest re-hashed). Read-only; works on
    ``offline:`` exports and on live (restored) stores alike."""
    run_dir = Path(run_dir).resolve()
    plan_dir = run_dir.parents[1]
    meta = json.loads((run_dir / G.RUN_FILE).read_text(encoding="utf-8"))
    manifest = json.loads((run_dir / "inputs" / "manifest.json").read_text(encoding="utf-8"))
    plan_ns, pns = meta["plan"]["namespace"], manifest["planning"]["namespace"]
    rewritten = rewrites.indexed_rewrites(run_dir, index)
    handles: dict[str | None, Any] = {}

    def h(ns: str | None) -> Any:
        if ns not in handles:
            handles[ns] = _ns_handle(pim, store_uri, ns, plan_dir)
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
                        path = _resolve(plan_dir, target)
                        want = target.split("#sha256=", 1)[-1]
                        tracked = rewritten.get(path)
                        actual = _sha(path) if path.is_file() else None
                        changed = bool(tracked and tracked == (want, actual) and actual != want)
                        ok = actual == want or changed
                        item["evidence"] = {
                            "target": target,
                            "path": path.relative_to(plan_dir).as_posix()
                            if path.is_relative_to(plan_dir)
                            else str(path),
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
    """Import the export into a fresh store of the archive's backend as a fork (``graph import
    --fork``: a separate writable identity) and answer the provenance queries from it. A
    restored Ladybug store gets a fresh owner, stopped again afterwards."""
    run_dir, dest = Path(run_dir).resolve(), Path(dest).resolve()
    rep = verify(run_dir)  # never restore an archive that does not verify
    if rep["problems"]:
        raise MomoError("archive-invalid", "the archive does not verify", problems=rep["problems"])
    backend = archive_backend(run_dir, rep["result_doc"], pim)  # the gate, before a store is created
    b = G.BACKENDS[backend]
    exe = pim_cli(pim)
    store = dest / G.STORE_DIRNAME
    if store.exists():
        raise MomoError("store-exists", f"{store} already exists")
    dest.mkdir(parents=True, exist_ok=True)
    if backend == "edn":
        store.mkdir()  # pim creates the store file, not its directory
    plan = G.PlanDir(run_dir.parents[1])
    imp = _cli(
        exe,
        "--store",
        b.uri(store),
        "graph",
        "import",
        file_dsn(run_dir / GRAPH_FILE),
        "--fork",
        edn_store=_edn_store(backend, store),
        plan=plan.name,
    )
    with G.open_store(pim, plan, store, backend=backend):
        traced = trace(pim, b.uri(store), run_dir)
    return {"result": "ok", "store": str(store), "backend": backend, "import": imp, "provenance": traced}


def scratch_dir() -> Path:
    return Path(tempfile.mkdtemp(prefix="momotron-restore-"))
