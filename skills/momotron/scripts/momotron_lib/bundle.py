"""Portable OKF plan bundles: create, freeze, digest, validate, approve (REQ-MOMO-004)."""

from __future__ import annotations

import hashlib
import os
import platform
import shutil
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from . import skill_root
from .config import Config, find_template
from .errors import MomoError
from .ledger import Ledger, now
from .schema import ID_RE, validate_plan, validate_process
from .yamlio import dump_yaml, load_yaml

DEFINITION_MEMBERS = ("plan.yaml", "plan-assets", "processes")
ROLES_DIR = "_roles"
PROCESS_ROOT = "processes"
WORKFLOW_ROOT = "planning/workflow"  # frozen planning workflow; outside the definition digest
# Consolidated root prompts: legacy reviewer role names resolve to the generic reviewer prompt
# (frozen under their original name so existing closures keep their paths).
ROLE_ALIASES = {"conformance-reviewer": "reviewer", "red-team-reviewer": "reviewer"}
MEMBERS = [
    ("plan.yaml", "Authoritative plan definition (MOMOTRON-PLAN)."),
    ("context.md", "Environment snapshot captured at authoring time."),
    ("references/", "Captured inputs: request, upstream bodies, prior evidence."),
    ("reviews/", "Review passes and imported HTML feedback."),
    ("plan-assets/", "Long descriptions and attachments referenced by plan.yaml."),
    ("processes/", "Frozen process closure pinned by processes/closure.yaml."),
    (
        "planning/",
        "Frozen planning workflow (planning/workflow/) and its closure; not part of the definition.",
    ),
    ("execution/", "Execution ledger (state.json), packets, results and receipts."),
    ("plan.html", "Rendered plan view with embedded review comments."),
]
SKIP_NAMES = {"__pycache__", ".DS_Store"}


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def portable_origin(entry, cfg: Config) -> str:
    """Provenance without machine paths: ``<tier>:<path relative to that tier's root>``."""
    from .config import catalog_dir, user_config_dir

    if entry.kind == "inline":
        return f"{entry.tier}:inline"
    src = Path(entry.ref).resolve()
    for label, base in (
        ("catalog", catalog_dir()),
        ("project", cfg.project_root),
        ("user", user_config_dir()),
    ):
        try:
            return f"{label}:{src.relative_to(Path(base).resolve()).as_posix()}"
        except ValueError:
            continue
    return f"{entry.tier}:external:{src.name}"


class Bundle:
    def __init__(self, path: str | os.PathLike):
        self.path = Path(path).resolve()
        if not (self.path / "plan.yaml").is_file():
            raise MomoError("not-a-bundle", f"{self.path} has no plan.yaml")

    # ------------------------------------------------------------- loading
    def plan(self) -> dict:
        return validate_plan(load_yaml(self.path / "plan.yaml"), str(self.path / "plan.yaml"))

    @property
    def id(self) -> str:
        return self.plan()["id"]

    def ledger(self) -> Ledger:
        return Ledger(self.path, self.id)

    def closure(self, root: str = PROCESS_ROOT) -> dict | None:
        p = self.path / root / "closure.yaml"
        return load_yaml(p) if p.is_file() else None

    def process(self, pid: str, root: str = PROCESS_ROOT) -> dict:
        p = self.path / root / pid / "process.yaml"
        if not p.is_file():
            where = "planning workflow" if root == WORKFLOW_ROOT else "frozen closure; run freeze"
            raise MomoError("process-not-frozen", f"process {pid!r} is not in the {where}")
        return validate_process(load_yaml(p), str(p))

    def process_dir(self, pid: str, root: str = PROCESS_ROOT) -> Path:
        return self.path / root / pid

    def workflow_closure(self) -> dict | None:
        return self.closure(WORKFLOW_ROOT)

    def workflow_digest(self) -> str | None:
        """Digest of the frozen planning workflow: every file under planning/workflow/."""
        root = self.path / WORKFLOW_ROOT
        if not root.is_dir():
            return None
        h = hashlib.sha256()
        for f in sorted(root.rglob("*")):
            if any(part in SKIP_NAMES for part in f.parts):
                continue
            if f.is_symlink():
                self.check_inside(f)
            if f.is_file():
                h.update(f"{f.relative_to(root).as_posix()}\0{sha256_file(f)}\n".encode())
        return h.hexdigest()

    def review_process_id(self) -> str | None:
        c = self.closure()
        return c["review_process"] if c else None

    def review_pid(self) -> str:
        rpid = self.review_process_id()
        if not rpid:
            raise MomoError("not-frozen", "bundle is not frozen; run `momotron freeze`")
        return rpid

    # -------------------------------------------------------------- digests
    def iter_definition_files(self) -> Iterable[Path]:
        for member in DEFINITION_MEMBERS:
            p = self.path / member
            if p.is_symlink():
                self.check_inside(p)
            if p.is_file():
                yield p
            elif p.is_dir():
                for f in sorted(p.rglob("*")):
                    if any(part in SKIP_NAMES for part in f.parts):
                        continue
                    if f.is_symlink():
                        self.check_inside(f)
                    if f.is_file():
                        yield f

    def check_inside(self, p: Path) -> None:
        target = p.resolve()
        if target != self.path and self.path not in target.parents:
            raise MomoError("path-escape", f"{p.relative_to(self.path)} resolves outside the bundle")

    def definition_digest(self) -> str:
        h = hashlib.sha256()
        for f in self.iter_definition_files():
            rel = f.relative_to(self.path).as_posix()
            h.update(f"{rel}\0{sha256_file(f)}\n".encode())
        return h.hexdigest()

    def process_digest(self, pid: str) -> str:
        c = self.closure() or {}
        entry = (c.get("processes") or {}).get(pid)
        if not entry:
            raise MomoError("process-not-frozen", f"process {pid!r} is not frozen")
        return entry["digest"]

    # ------------------------------------------------------------ OKF index/log
    def write_index(self) -> None:
        plan = load_yaml(self.path / "plan.yaml")
        rows = []
        for name, desc in MEMBERS:
            if (self.path / name.rstrip("/")).exists():
                rows.append(f"| [`{name}`]({name}) | {desc} |")
        rows.append("| [`log.md`](log.md) | Newest-first bundle history (projection of the ledger). |")
        text = (
            f"# {plan.get('title', plan.get('id'))}\n\nBundle `{plan.get('id')}` "
            "(okf_spec `MOMOTRON-PLAN`). Members listed only when present.\n\n"
            "| Member | Description |\n| :-- | :-- |\n" + "\n".join(rows) + "\n"
        )
        (self.path / "index.md").write_text(text, encoding="utf-8")

    def log(self, event: str) -> None:
        p = self.path / "log.md"
        head = "# Log\n\nNewest first.\n\n"
        body = p.read_text(encoding="utf-8")[len(head) :] if p.is_file() else ""
        p.write_text(f"{head}- {now()} {event}\n{body}", encoding="utf-8")

    # ------------------------------------------------------------ validation
    def validate(self, graph: bool = True) -> dict:
        problems: list[dict] = []
        warnings: list[str] = []

        def bad(code, msg):
            problems.append({"code": code, "message": msg})

        try:
            plan = self.plan()
        except MomoError as e:
            return {"valid": False, "problems": [e.to_json()], "warnings": [], "frozen": False}

        for i, s in enumerate(plan["steps"]):
            for rel in [s.get("description_asset"), *s.get("attachments", [])]:
                if rel and not (self.path / rel).is_file():
                    bad("missing-asset", f"steps[{i}] references missing {rel}")
        for f in self.path.rglob("*"):
            if f.is_symlink():
                try:
                    self.check_inside(f)
                except MomoError as e:
                    bad(e.code, e.message)

        wf = self.workflow_closure()
        if wf is not None:
            self._check_closure_files(wf, WORKFLOW_ROOT, bad)
        elif (self.path / WORKFLOW_ROOT).exists():
            bad("closure-tampered", "planning/workflow/ has no closure.yaml")

        closure = self.closure()
        if closure is None:
            warnings.append("not frozen: run `momotron freeze` before review or approval")
        else:
            procs = closure.get("processes") or {}
            self._check_closure_files(closure, PROCESS_ROOT, bad)
            for pid in referenced_processes(plan):
                if pid not in procs:
                    bad("process-not-frozen", f"plan references process {pid!r} absent from closure")
            if closure.get("review_process") not in procs:
                bad("process-not-frozen", "review process absent from closure")
            if graph and not problems:
                from .graph import build_graph

                try:
                    build_graph(self)
                except MomoError as e:
                    bad(e.code, e.message)
        return {
            "valid": not problems,
            "problems": problems,
            "warnings": warnings,
            "frozen": closure is not None,
        }

    def _check_closure_files(self, closure: dict, root: str, bad) -> None:
        for pid, entry in (closure.get("processes") or {}).items():
            pdir = self.process_dir(pid, root)
            actual = {}
            if pdir.is_dir():
                for f in sorted(pdir.rglob("*")):
                    if f.is_file() and not any(x in SKIP_NAMES for x in f.parts):
                        actual[f.relative_to(pdir).as_posix()] = sha256_file(f)
            if actual != entry["files"]:
                changed = sorted(
                    set(actual) ^ set(entry["files"])
                    | {k for k in actual if entry["files"].get(k) != actual[k]}
                )
                bad("closure-tampered", f"{root}: process {pid!r} differs from closure.yaml: {changed}")
            try:
                self.process(pid, root)
            except MomoError as e:
                bad(e.code, e.message)
        for role, digest in (closure.get("roles") or {}).items():
            rp = self.path / root / ROLES_DIR / f"{role}.md"
            if not rp.is_file() or sha256_file(rp) != digest:
                bad("closure-tampered", f"{root}: role {role!r} differs from closure.yaml")

    def require_valid(self) -> None:
        v = self.validate()
        if not v["valid"]:
            raise MomoError(
                "bundle-invalid", "; ".join(p["message"] for p in v["problems"]), problems=v["problems"]
            )
        if not v["frozen"]:
            raise MomoError("not-frozen", "bundle is not frozen; run `momotron freeze`")

    # -------------------------------------------------------------- approval
    def approval_state(self, state: dict | None = None) -> dict:
        state = state if state is not None else self.ledger().read()
        if not state["approvals"]:
            return {"state": "none"}
        latest = state["approvals"][-1]
        digest = self.definition_digest()
        current = latest["digest"] == digest
        return {"state": "current" if current else "stale", "approval": latest, "current_digest": digest}


# ------------------------------------------------------------------ helpers


def referenced_processes(plan: dict) -> list[str]:
    return [s["process"] for s in plan["steps"] if s["type"] == "process"]


def new_bundle(
    cfg: Config, plan_id: str, title: str, objective: str, plans_root: Path | None = None
) -> Bundle:
    if not ID_RE.match(plan_id):
        raise MomoError("invalid-id", f"invalid plan id {plan_id!r}")
    root = plans_root or cfg.plans_root
    path = root / plan_id
    if path.exists():
        raise MomoError("exists", f"{path} already exists")
    tmpl, _tier = find_template(cfg, "plan")
    path.mkdir(parents=True)
    for d in ("references", "reviews", "plan-assets"):
        (path / d).mkdir()
    plan = {
        "schema_version": 1,
        "id": plan_id,
        "type": "Plan",
        "okf_spec": "MOMOTRON-PLAN",
        "title": title,
        "objective": objective,
        "motivation": "",
        "review_process": cfg.values["review_process"],
        "bindings": {},
        "epics": [],
        "steps": [],
        "criteria": [],
    }
    (path / "plan.yaml").write_text(dump_yaml(plan), encoding="utf-8")
    snapshot = (
        f"- host: `{platform.node()}`\n- platform: `{platform.platform()}`\n"
        f"- python: `{platform.python_version()}`\n- captured: `{now()}`"
    )
    ctx_src = tmpl / "context.md"
    text = ctx_src.read_text(encoding="utf-8").replace("{snapshot}", snapshot)
    (path / "context.md").write_text(text, encoding="utf-8")
    b = Bundle(path)
    b.log(f"created plan `{plan_id}`")
    b.write_index()
    return b


def _load_entry(entry) -> tuple[dict, Path | None]:
    if entry.kind == "inline":
        return validate_process(entry.ref, entry.origin), None
    pdir = Path(entry.ref)
    p = pdir / "process.yaml"
    if not p.is_file():
        raise MomoError("process-not-found", f"process {entry.id!r}: {p} not found")
    return validate_process(load_yaml(p), str(p)), pdir


def _process_roles(doc: dict) -> set[str]:
    out = set()
    for n in doc["nodes"]:
        ex = n.get("executor") or {}
        if ex.get("kind") == "agent" and is_builtin_role(ex["role"]):
            out.add(ex["role"])
    return out


def is_builtin_role(role: str) -> bool:
    return "/" not in role and not role.endswith(".md")


def _contains_gate(pid: str, docs: dict[str, dict]) -> bool:
    for n in docs[pid]["nodes"]:
        if n["type"] == "gate":
            return True
        if n["type"] == "subprocess" and _contains_gate(n["process"], docs):
            return True
    return False


def designated_approval_gate(doc: dict) -> str:
    """The single root-level gate whose ``approve`` outcome authorizes product execution.

    Declared by ``approval_gate``; otherwise inferred only when exactly one root-level gate
    offers ``approve``. Gates inside subprocesses never authorize (REQ-MOMO-014.g).
    """
    if doc.get("approval_gate"):
        return doc["approval_gate"]
    cands = [
        n["id"]
        for n in doc["nodes"]
        if n["type"] == "gate" and "approve" in (n.get("outcomes") or ["approve", "reject"])
    ]
    if len(cands) != 1:
        raise MomoError(
            "approval-gate-ambiguous",
            f"review process {doc['id']!r} must designate its product approval gate with "
            f"`approval_gate` (root-level gates offering approve: {cands})",
        )
    return cands[0]


def resolve_closure(
    cfg: Config, roots: list[str]
) -> tuple[dict[str, dict], dict[str, tuple[Any, Path | None]]]:
    """Resolve the transitive process closure of ``roots`` through config (catalog/user/project/cli)."""
    queue = list(roots)
    docs: dict[str, dict] = {}
    srcs: dict[str, tuple[Any, Path | None]] = {}
    refs: dict[str, list[str]] = {}
    while queue:
        pid = queue.pop(0)
        if pid in docs:
            continue
        entry = cfg.processes.get(pid)
        if entry is None:
            raise MomoError("process-not-found", f"process {pid!r} is not defined in catalog or config")
        doc, pdir = _load_entry(entry)
        if doc["id"] != pid:
            raise MomoError(
                "process-invalid", f"process at {entry.origin} declares id {doc['id']!r}, expected {pid!r}"
            )
        docs[pid] = doc
        srcs[pid] = (entry, pdir)
        refs[pid] = [n["process"] for n in doc["nodes"] if n["type"] == "subprocess"]
        queue.extend(refs[pid])

    # recursive subprocess references (REQ-MOMO-005.d)
    visiting: set[str] = set()
    done: set[str] = set()

    def visit(pid: str, chain: list[str]):
        if pid in visiting:
            raise MomoError(
                "recursive-subprocess",
                f"recursive subprocess reference: {' -> '.join(chain + [pid])}; a wrapper that "
                "replaces a process must reference its base under a distinct id",
            )
        if pid in done:
            return
        visiting.add(pid)
        for r in refs[pid]:
            visit(r, chain + [pid])
        visiting.discard(pid)
        done.add(pid)

    for pid in docs:
        visit(pid, [])
    return docs, srcs


def write_closure(dest_root: Path, cfg: Config, docs: dict, srcs: dict, roles: set[str], meta: dict) -> dict:
    """Copy each resolved process, plus built-in roles, into ``dest_root`` (replaced atomically
    by directory rename) and write ``closure.yaml``. Returns the closure document."""
    staging = dest_root.with_name(f".{dest_root.name}.staging")
    if staging.exists():
        shutil.rmtree(staging)
    staging.mkdir(parents=True)
    closure: dict[str, Any] = dict(meta, processes={}, roles={})
    try:
        for pid, doc in docs.items():
            entry, pdir = srcs[pid]
            dest = staging / pid
            if pdir is None:
                dest.mkdir()
                (dest / "process.yaml").write_text(dump_yaml(entry.ref), encoding="utf-8")
                (dest / "index.md").write_text(
                    f"# {doc['title']}\n\nInline process `{pid}` frozen from config.\n"
                )
            else:
                shutil.copytree(pdir, dest, ignore=shutil.ignore_patterns(*SKIP_NAMES), symlinks=False)
            for n in doc["nodes"]:
                ex = n.get("executor") or {}
                if ex.get("kind") == "agent" and not is_builtin_role(ex["role"]):
                    if not (dest / ex["role"]).is_file():
                        raise MomoError(
                            "missing-asset", f"process {pid!r} node {n['id']!r} role {ex['role']} not found"
                        )
            files = {
                f.relative_to(dest).as_posix(): sha256_file(f) for f in sorted(dest.rglob("*")) if f.is_file()
            }
            h = hashlib.sha256("".join(f"{k}\0{v}\n" for k, v in files.items()).encode()).hexdigest()
            closure["processes"][pid] = {
                "version": doc["version"],
                "title": doc["title"],
                "kind": doc.get("kind", "general"),
                "source": {"tier": entry.tier, "kind": entry.kind, "origin": portable_origin(entry, cfg)},
                "digest": h,
                "files": files,
            }
        rdir = staging / ROLES_DIR
        for role in sorted(roles):
            src = skill_root() / "agents" / f"{ROLE_ALIASES.get(role, role)}.md"
            if not src.is_file():
                raise MomoError("missing-asset", f"built-in role {role!r} not found in skill agents/")
            rdir.mkdir(exist_ok=True)
            shutil.copy2(src, rdir / f"{role}.md")
            closure["roles"][role] = sha256_file(rdir / f"{role}.md")
        (staging / "closure.yaml").write_text(dump_yaml(closure), encoding="utf-8")
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    old = dest_root.with_name(f".{dest_root.name}.old")
    if old.exists():
        shutil.rmtree(old)
    if dest_root.exists():
        os.replace(dest_root, old)
    os.replace(staging, dest_root)
    if old.exists():
        shutil.rmtree(old)
    return closure


def freeze_into(path: Path, plan: dict, cfg: Config) -> dict:
    """Write the product/review closure for ``plan`` into ``path/processes`` (no ledger access)."""
    review_pid = plan.get("review_process") or cfg.values["review_process"]
    docs, srcs = resolve_closure(cfg, [review_pid, *referenced_processes(plan)])
    for pid in referenced_processes(plan):
        if docs[pid].get("kind") == "planning":
            raise MomoError(
                "process-invalid",
                f"plan step references planning process {pid!r}; planning "
                "processes run only in the planning phase (`momotron plan start`)",
            )
    if docs[review_pid].get("kind") == "planning":
        raise MomoError("process-invalid", f"review process {review_pid!r} is a planning process")
    if not _contains_gate(review_pid, docs):
        raise MomoError(
            "review-without-gate",
            f"review process {review_pid!r} has no human gate; approval cannot be delegated to an agent",
        )
    designated_approval_gate(docs[review_pid])

    roles: set[str] = set()
    for s in plan["steps"]:
        ex = s.get("executor") or {}
        if ex.get("kind") == "agent" and is_builtin_role(ex["role"]):
            roles.add(ex["role"])
    for doc in docs.values():
        roles |= _process_roles(doc)
    meta = {
        "schema_version": 1,
        "id": f"{plan['id']}-closure",
        "type": "Closure",
        "okf_spec": "MOMOTRON-PLAN",
        "review_process": review_pid,
    }
    write_closure(path / "processes", cfg, docs, srcs, roles, meta)
    return {"processes": sorted(docs), "roles": sorted(roles), "review_process": review_pid}


def freeze(bundle: Bundle, cfg: Config) -> dict:
    """Snapshot the full transitive process closure into the bundle (REQ-MOMO-004.b).

    Holds the publication lock so a freeze never interleaves with candidate publication."""
    from . import ledger as L

    led = bundle.ledger()
    with led.publication_locked():
        state = led.read()
        L.require_no_publication(state, "freezing the process closure")
        if state.get("locked_digest"):
            raise MomoError(
                "definition-locked",
                "product execution has started; definitions are immutable — create a successor",
            )
        out = freeze_into(bundle.path, bundle.plan(), cfg)
    bundle.log(
        f"froze {len(out['processes'])} process(es): {', '.join(out['processes'])}; "
        f"review process `{out['review_process']}`"
    )
    bundle.write_index()
    return dict(out, digest=bundle.definition_digest())


def freeze_workflow(bundle: Bundle, cfg: Config, planning_pid: str, revision_pid: str) -> dict:
    """Freeze the planning workflow closure into planning/workflow/ (REQ-MOMO-014.b)."""
    docs, srcs = resolve_closure(cfg, [planning_pid, revision_pid])
    for pid in (planning_pid, revision_pid):
        if docs[pid].get("kind") != "planning":
            raise MomoError("process-invalid", f"{pid!r} is not a planning process (kind: planning)")
    roles: set[str] = set()
    for doc in docs.values():
        roles |= _process_roles(doc)
    meta = {
        "schema_version": 1,
        "id": f"{bundle.id}-planning-workflow",
        "type": "Closure",
        "okf_spec": "MOMOTRON-PLAN",
        "planning_process": planning_pid,
        "revision_process": revision_pid,
    }
    (bundle.path / "planning").mkdir(exist_ok=True)
    closure = write_closure(bundle.path / WORKFLOW_ROOT, cfg, docs, srcs, roles, meta)
    return {"processes": sorted(docs), "roles": sorted(roles), "closure": closure}


RESERVED_BINDINGS = ("bundle", "process")


def parse_bindings(bundle: Bundle, binds: list[str], extra_names=()) -> dict[str, str]:
    """Resolve ``--bind name=path``. Declared names are the product plan's ``bindings`` plus
    ``extra_names`` (planning bindings, declared before any product plan exists). One logical
    name is one location in every phase: a name declared by both is the same binding."""
    declared = set(bundle.plan().get("bindings") or {}) | set(extra_names)
    out: dict[str, str] = {}
    for item in binds or []:
        if "=" not in item:
            raise MomoError("binding-invalid", f"--bind expects name=path, got {item!r}")
        name, path = item.split("=", 1)
        if name in RESERVED_BINDINGS:
            raise MomoError("binding-reserved", f"{name!r} is a reserved working-directory name")
        if name in out:
            raise MomoError("binding-duplicate", f"binding {name!r} supplied more than once")
        if name not in declared:
            raise MomoError(
                "binding-unknown",
                f"no binding {name!r} is declared by the plan or the planning workflow "
                f"(declared: {sorted(declared)}); declare a planning binding with "
                f"`plan start --planning-binding {name}`",
            )
        p = Path(path).expanduser().resolve()
        if not p.is_dir():
            raise MomoError("binding-invalid", f"binding {name!r}: {p} is not a directory")
        out[name] = str(p)
    return out


def record_bindings(bundle: Bundle, bindings: dict[str, str]) -> None:
    """Record machine bindings as ledger observations, never in plan.yaml (REQ-MOMO-004.f)."""
    if not bindings:
        return

    def mut(state):
        # Merge: a newly supplied name replaces its earlier location; other names are kept.
        state["bindings"] = {**(state.get("bindings") or {}), **bindings}
        state["observations"].append(
            {"at": now(), "kind": "bindings", "host": platform.node(), "bindings": dict(bindings)}
        )

    bundle.ledger().transact(mut, event=f"bindings recorded: {sorted(bindings)}")


def record_approval(
    bundle: Bundle, actor: str, evidence: str, review_run: str | None, expected_revision: int | None = None
) -> dict:
    digest = bundle.definition_digest()
    rpid = bundle.review_process_id()
    approval = {
        "at": now(),
        "actor": actor,
        "evidence": evidence,
        "digest": digest,
        "review_process": rpid,
        "review_process_digest": bundle.process_digest(rpid) if rpid else None,
        "review_run": review_run,
    }

    def mut(state):
        state["approvals"].append(approval)

    bundle.ledger().transact(mut, expected_revision, event=f"approved by {actor}")
    bundle.log(f"approved by {actor} at digest {digest[:12]}")
    return approval
