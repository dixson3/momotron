"""Discovery pointers and run-local supervision authority."""

import hashlib
import json
import math
import os
import secrets
import shutil
import sqlite3
import subprocess
import tempfile
import time
from contextlib import closing
from pathlib import Path

from . import __version__, config, observer_control, worktree
from . import graph_execute as X
from . import graph_layout as G
from .cli import command
from .errors import MomoError
from .graph_planning import Planner
from .supervision import read_object, require_state, state_for


def configure(parser):
    subs = parser.add_subparsers(dest="action", required=True)
    serve = subs.add_parser("serve")
    serve.add_argument("--once", action="store_true")
    register = subs.add_parser("register")
    register.add_argument("plan")
    for name in ("project", "workspace", "run"):
        register.add_argument("--" + name, required=True)
    register.add_argument("--acpx-agent")
    register.add_argument("--model")
    register.add_argument("--timeout", type=int, default=1800)
    register.add_argument("--require-linked-worktree", action="store_true")
    register.add_argument("--restart-delays", type=float, nargs="+", default=[5, 30, 120])
    for name, default in [("poll", 30), ("probe", 5), ("restart-window", 1800), ("restart-limit", 3)]:
        register.add_argument("--" + name, type=float, default=default)
    for action in ("inspect", "unregister", "suspend", "drain", "resume", "stop"):
        sub = subs.add_parser(action)
        sub.add_argument("id")
        if action == "stop":
            sub.add_argument("--hard", action="store_true")
        if action == "resume":
            sub.add_argument(
                "--reviewed-restart",
                metavar="ID",
                help="acknowledge the last escalated restart after reviewing it",
            )


def identity(path):
    path = Path(path).resolve(strict=True)
    stat = path.stat()
    return [str(path), stat.st_dev, stat.st_ino]


def digest(data):
    return hashlib.sha256(data).hexdigest()


def persist(path, state):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        f.write(json.dumps(state, sort_keys=True).encode())
        f.flush()
        os.fsync(f.fileno())
    os.replace(f.name, path)
    fd = os.open(path.parent, os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def project_settings(project):
    path = project / ".momotron" / "config.json"
    settings = read_object(path.read_text()).get("acpx", {}) if path.exists() else {}
    if not isinstance(settings, dict):
        raise ValueError("invalid project settings")
    return settings


def credential_references(project):
    references = project_settings(project).get("credential_files", {})
    if not isinstance(references, dict):
        raise ValueError("invalid credential references")
    pins = {}
    for name, value in references.items():
        if not name.isidentifier() or not isinstance(value, str):
            raise ValueError("invalid credential reference")
        try:
            path = (project / value).resolve(strict=True)
        except (OSError, RuntimeError) as exc:
            raise ValueError("credential file unavailable") from exc
        if not path.is_file() or not os.access(path, os.R_OK):
            raise ValueError("credential file unavailable")
        pins[name] = identity(path)
    return pins


def check_binding(spec, *, observing=False, startup_id=None):
    project = Path(spec["project"])
    workspace = Path(spec["workspace"])
    if credential_references(project) != spec["credential_references"]:
        raise ValueError("credential reference changed")
    cfg = config.resolve(project)
    plan = G.locate(cfg, spec["plan"])
    latest = plan.latest_run_id()
    if latest != spec["run"]:
        return {"result": "superseded", "expected_run_id": spec["run"], "actual_run_id": latest}
    pim = G.binding(cfg.values)
    run = plan.run(spec["run"])
    if G.binding_drift(pim, run.path):
        raise ValueError("binding drift")
    G.resume(plan, pim, run.run_id, workspace)
    doc = X._controller_doc(run, allow_stopped=True)
    if X.select_controller(run, doc, "native") != "native":
        raise ValueError("native controller required")
    observer_control.check_workspace(run, doc, workspace)
    worktree.verify(run, workspace, doc=doc, require=spec["require_linked_worktree"])
    native = doc.get("native") or {}
    starting = bool(
        startup_id and native.get("launch_id") == startup_id and native.get("phase") == "starting"
    )
    if native and not starting and native.get("supervision_capable") is not True:
        raise ValueError("unverified controller")
    if native:
        receipt = X._read(run.path / "controller" / native["launch_id"] / "receipt.json")
        if receipt != native or (not observing and native.get("phase") != "running"):
            raise ValueError("inconsistent child evidence")
        expected = dict(
            protocol=1,
            worker_timeout=spec["timeout"],
            agent=spec["acpx_agent"],
            model=spec["model"],
            run_id=run.run_id,
            workspace=str(workspace),
            store_uuid=run.meta["store"]["store_uuid"],
        )
        if any(native.get(key) != value for key, value in expected.items()):
            raise ValueError("native receipt mismatch")
        if identity(native["exe"]) != identity(spec["executable"]):
            raise ValueError("executable mismatch")
        if (
            (not native["ready"] and not starting)
            or not native["tick"]
            or native["boot"] != X.boot()
            or (not observing and X.process_identity(native["pid"]) != native["tick"])
        ):
            raise ValueError("unverified process")
    with G.open_run_store(pim, run) as store:
        planner = Planner(run, pim, store)
        revision = planner.validated_subject()
        if not revision or planner.latest()["digest"] != revision:
            raise ValueError("validated revision required")
    paths = [
        project,
        plan.plan_file,
        plan.path,
        plan.state_base,
        run.path,
        workspace,
        run.store_dir,
        spec["executable"],
    ]
    files = [project / ".momotron" / name for name in ("config.json", "policy.json")]
    files.extend([run.path / G.RUN_FILE, plan.plan_file, Path(spec["executable"])])
    branch = subprocess.run(
        ["git", "-C", str(workspace), "symbolic-ref", "-q", "HEAD"], capture_output=True, check=False
    )
    if branch.returncode not in (0, 1) and (workspace / ".git").exists():
        raise ValueError("unverifiable branch")
    pins = {
        "paths": [identity(path) for path in paths],
        "revision": revision,
        "pim_site": identity(Path(pim.__file__).resolve().parents[1]),
        "branch": branch.stdout.decode().strip(),
        "version": __version__,
        "files": [digest(path.read_bytes()) if path.exists() else None for path in files],
    }
    if pins != spec.get("pins", pins):
        raise ValueError("registration drift")
    return pins


def transition(run, state, action, reviewed_restart=None):
    if state["desired"] == "removed":
        raise ValueError("registration removed")
    desired = "suspended"
    if action == "resume":
        from .supervision import require_resume

        observer_control.require_active(run)
        pins = check_binding(state["spec"], observing=True)
        if pins.get("result") == "superseded":
            return pins
        require_resume(run, state)
        if reviewed_restart is not None:
            from .supervision import recent_restarts, valid_restart_clock

            escalation = state.get("escalation") or {}
            now = time.monotonic()
            if (
                escalation.get("reason") != "restart-limit"
                or (escalation.get("evidence") or [None])[-1] != reviewed_restart
                or state.get("reservation")
                or not valid_restart_clock(state, X.boot(), now)
                or len(recent_restarts(state, now)) >= state["spec"]["restart_limit"]
            ):
                raise ValueError("unmatched escalation or exhausted restart budget")
            state["last_review"] = dict(escalation=state.pop("escalation"), reviewed_at=now)
        desired = "running"
    elif state["desired"] == "stopped":
        raise ValueError("service stopped")
    elif action == "drain":
        doc = X._controller_doc(run)
        attempt = doc.get("dispatch_attempt")
        if attempt and not (run.path / "attempts" / attempt / "ack.json").exists():
            desired = "draining"
            state["drain_attempt"] = attempt
    if desired != state["desired"] or reviewed_restart is not None:
        from .supervision import invalidate

        invalidate(state, desired)
        persist(run.path / "supervision.json", state)
    return dict(result="ok", id=state["id"], desired=desired, generation=state["generation"])


def reconcile(db, root, spec, action, requested_id=None, hard=False, reviewed_restart=None):
    plan = G.locate(config.resolve(Path(spec["project"])), spec["plan"])
    actual = plan.latest_run_id()
    if action == "register" and actual != spec["run"]:
        return dict(result="superseded", expected_run_id=spec["run"], actual_run_id=actual)
    run = plan.run(spec["run"])
    path = run.path / "supervision.json"
    key = str(run.path)
    if action == "stop":

        def validate():
            state = require_state(run)
            if (
                state["id"] != requested_id
                or state["registry"] != identity(root)
                or state["spec"] != spec
                or state["desired"] == "removed"
                or state["spec"]["pins"]["paths"][4] != identity(run.path)
            ):
                raise ValueError("invalid stop target")

        from .service_scheduler import reset

        reply = observer_control.stop(run, hard=hard, validate=validate)
        with X._controller_lock(run):
            reset(db, requested_id, require_state(run), spec)
        return reply

    with X._controller_lock(run):
        row = db.execute("SELECT id, spec, status FROM registry WHERE path=?", (key,)).fetchone()
        state: dict | None = state_for(run)
        if action == "register":
            if row and row[2] == "active" and not state:
                raise ValueError("missing authority")
            pins = check_binding(spec)
            if pins.get("result") == "superseded":
                return pins
            spec["pins"] = pins
            if not row:
                if state and (state["desired"] != "removed" or state["registry"] != identity(root)):
                    raise ValueError("missing pointer")
                rid = secrets.token_hex(16)
                db.execute("INSERT INTO registry VALUES (?,?,?,?)", (key, rid, json.dumps(spec), "pending"))
                row = rid, json.dumps(spec), "pending"
        if not row or (requested_id and requested_id != row[0]) or read_object(row[1]) != spec:
            raise ValueError("registration conflict")
        rid, _, status = row
        if status == "pending" and action == "register" and (not state or state["desired"] == "removed"):
            state = dict(
                id=rid,
                registry=identity(root),
                spec=spec,
                desired="running",
                generation=1 if not state else state["generation"] + 1,
                launch_id=(X._controller_doc(run, allow_stopped=True).get("native") or {}).get("launch_id"),
                reservation=None,
                restarts=[],
                wakes=[],
                policy=dict(boot=X.boot(), last=time.monotonic()),
            )
            persist(path, state)
        if not state or state["id"] != rid or state["registry"] != identity(root) or state["spec"] != spec:
            raise ValueError("registry mismatch")
        if action in ("resume", "suspend", "drain") and status == "active":
            from .service_scheduler import reset

            response = transition(run, state, action, reviewed_restart)
            body = reset(db, rid, state, spec)
            if state["desired"] == "draining":
                doc = X._controller_doc(run, allow_stopped=True)
                native = doc.get("native") or {}
                if not native or not X._alive(native.get("pid")):
                    body["unfinished_attempt"] = state["drain_attempt"]
                    db.execute("UPDATE samples SET body=? WHERE id=?", (json.dumps(body), rid))
            return response
        if action == "unregister":
            if state["spec"]["pins"]["paths"][4] != identity(run.path):
                raise ValueError("run directory replaced")
            from .supervision import require_cleanup

            require_cleanup(run, state)
            if state["desired"] != "removed":
                state.update(desired="removed", generation=state["generation"] + 1)
                persist(path, state)
            db.execute("DELETE FROM registry WHERE id=?", (rid,))
            return {"result": "ok", "id": rid, "status": "removed"}
        if (
            (state["desired"] != "running" and action != "inspect")
            or status not in ("pending", "active")
            or (status == "pending" and action != "register")
        ):
            raise ValueError("registration inactive")
        if action == "inspect":
            if state["desired"] == "draining":
                from .supervision import complete_drain

                if not complete_drain(run, state):
                    native = X._controller_doc(run, allow_stopped=True).get("native") or {}
                    if not native or not X._alive(native.get("pid")):
                        return dict(
                            result="ok",
                            id=rid,
                            status="draining",
                            generation=state["generation"],
                            unfinished_attempt=state["drain_attempt"],
                        )
            pins = check_binding(spec, observing=True)
            if pins.get("result") == "superseded":
                return pins
        from .service_scheduler import reset

        if status == "pending":
            reset(db, rid, state, spec)
        db.execute("UPDATE registry SET status='active' WHERE id=?", (rid,))
        return {"result": "ok", "id": rid, "status": "active", "generation": state["generation"]}


@command("service", "Manage native run registrations", configure)
def service_command(args):
    from .service_scheduler import bounded

    if args.action in ("register", "resume"):
        return bounded(service, args, getattr(args, "probe", 5))
    return service(args)


def service(args):
    root = Path(os.getenv("MOMOTRON_SERVICE_ROOT", Path.home() / ".local/state/momotron/service")).absolute()
    try:
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        if root.is_symlink() or root.stat().st_uid != os.getuid() or root.stat().st_mode & 0o077:
            raise ValueError("private registry required")
        with closing(sqlite3.connect(root / "registry.sqlite", isolation_level=None)) as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS registry(path TEXT PRIMARY KEY,id TEXT UNIQUE,spec TEXT,status TEXT)"
            )
            from . import service_scheduler as scheduler

            scheduler.initialize(db)
            if args.action == "serve":
                from .service_launch import perform

                return scheduler.serve(db, once=args.once, action=scheduler.inert if args.once else perform)
            if args.action == "inspect":
                return scheduler.inspect_cached(db, args.id)
            if args.action == "register":
                spec = {k: v for k, v in vars(args).items() if k not in ("command", "action", "_fn")}
                for key in ("project", "workspace"):
                    spec[key] = str(Path(spec[key]).resolve(strict=True))
                for key in ("poll", "probe", "restart_window", "restart_limit", "timeout"):
                    if not math.isfinite(spec[key]) or spec[key] <= 0:
                        raise ValueError("invalid interval")
                if any(not math.isfinite(delay) or delay <= 0 for delay in spec["restart_delays"]):
                    raise ValueError("invalid restart delay")
                project = Path(spec["project"])
                settings = project_settings(project)
                spec["credential_references"] = credential_references(project)
                spec["acpx_agent"] = spec["acpx_agent"] or settings.get("agent", "claude")
                if spec["model"] is None:
                    spec["model"] = settings.get("model")
                executable = shutil.which("acpx")
                if not executable or not float(spec["restart_limit"]).is_integer():
                    raise ValueError("invalid executable or restart limit")
                # Keep the launcher directory on PATH for sibling interpreters such as
                # node. check_binding separately pins the resolved target and bytes.
                spec["executable"] = os.path.abspath(executable)
            else:
                row = db.execute("SELECT spec FROM registry WHERE id=?", (args.id,)).fetchone()
                if not row:
                    raise ValueError("unknown registration")
                spec = read_object(row[0])
            return reconcile(
                db,
                root,
                spec,
                args.action,
                getattr(args, "id", None),
                getattr(args, "hard", False),
                getattr(args, "reviewed_restart", None),
            )
    except (ValueError, KeyError, TypeError, OSError, sqlite3.Error) as exc:
        raise MomoError("service-binding", "Registration unavailable or inconsistent") from exc
