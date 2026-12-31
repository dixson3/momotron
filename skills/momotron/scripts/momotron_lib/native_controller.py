"""Detached controller process and per-launch durable receipts."""

import os
import platform
import shutil
import subprocess
import sys
import time
import uuid
from pathlib import Path

from . import child_argv, entry_argv
from . import graph_execute as X
from . import graph_layout as G
from . import graph_planning as P
from . import pim_backend as PB
from .errors import MomoError

START_TIMEOUT = 30
LEASE_TTL = 60


def record(run, doc, receipt):
    doc.update(mode="native", protocol=1, native=receipt)
    X._write_controller_doc(run, doc)
    X.T._write_json(run.path / "controller" / receipt["launch_id"] / "receipt.json", receipt)


def launch(
    pl,
    sessions,
    workspace,
    timeout,
    wait,
    wait_timeout,
    require_linked_worktree=False,
    *,
    service_ticket=None,
) -> dict:
    from .observer_control import capture_generation, check_generation

    run = pl.run
    generation = getattr(pl, "control_generation", None)
    if generation is None:
        generation = capture_generation(run)
    launch_id = service_ticket["launch_id"] if service_ticket else "native-" + uuid.uuid4().hex
    directory = run.path / "controller" / launch_id
    path = directory / "receipt.json"
    PB.discard_read_view()
    with X.launch_guard(run), X._controller_lock(run):
        check_generation(run, generation)
        doc = X._controller_doc(run)
        from .supervision import require_claim

        require_claim(run)
        from .service_launch import authority_locked, environment

        approved = authority_locked(run, service_ticket)
        X.select_controller(run, doc, "native")
        X.reject_native(doc)
        lease = doc.get("lease") or {}
        if X._active_prompt(doc) or (
            lease.get("expires", 0) > time.time()
            and (lease["host"] != platform.node() or X._alive(lease["pid"]))
        ):
            raise MomoError("controller-busy", "controller already active")
        if decision := X.recovery_gate(pl, doc):
            return decision
        from .worktree import verify

        evidence = verify(run, workspace, doc=doc, require=require_linked_worktree)
        directory.mkdir()
        receipt: dict = dict(
            **evidence,
            mode="native",
            control_generation=generation,
            python=entry_argv(os.environ.get("MOMOTRON_PYTHON"))[0],
            protocol=1,
            ttl=LEASE_TTL,
            launch_id=launch_id,
            run_id=run.run_id,
            store_uuid=run.meta["store"]["store_uuid"],
            plan=str(run.plan.path),
            plan_given=str(run.plan.given_path),
            project=str(run.plan.project_root),
            project_given=str(run.plan.given_project_root),
            run_dir=str(run.path),
            heartbeat_file=str(run.path / X.CONTROLLER_FILE),
            workspace=str(Path(workspace).resolve()),
            workspace_given=os.path.join(Path.cwd(), getattr(pl, "sync_workspace", workspace)),
            worker_timeout=timeout or (doc.get("native") or {}).get("worker_timeout") or 1800,
            wait_timeout=wait_timeout,
            host=platform.node(),
            owner=service_ticket["owner"] if service_ticket else "controller-" + uuid.uuid4().hex,
            phase="starting",
            ready=False,
            deadline=time.time() + START_TIMEOUT,
            agent=sessions.agent,
            model=sessions.model,
            exe=shutil.which(sessions.exe) or sessions.exe,
        )
        if service_ticket:
            receipt["service_ticket"] = service_ticket
        if evidence:
            doc["worktree"]["launches"] = sorted([*doc["worktree"]["launches"], launch_id])
        record(run, doc, receipt)
        try:
            verify(run, sessions.cwd, doc=doc)
            with (directory / "stderr.log").open("wb") as log:
                from .observer_shutdown import launch

                proc = launch(
                    run,
                    "native-controller",
                    lambda: subprocess.Popen(
                        child_argv(
                            "native_controller",
                            "child",
                            receipt["plan"],
                            run.run_id,
                            launch_id,
                            str(Path(pl.pim.__file__).resolve().parents[1]),
                            receipt["project"],
                            receipt["plan_given"],
                            receipt["run_dir"],
                            receipt["project_given"],
                        ),
                        env=environment(run, approved) if approved else None,
                        cwd=workspace if approved else None,
                        stdin=subprocess.DEVNULL,
                        stdout=subprocess.DEVNULL,
                        stderr=log,
                        start_new_session=True,
                        close_fds=True,
                    ),
                    turn=launch_id,
                )
            receipt.update(pid=proc.pid, tick=X.process_identity(proc.pid), boot=X.boot())
            record(run, doc, receipt)
        except Exception as exc:
            receipt.update(phase="failed", reason=str(exc))
            record(run, doc, receipt)
            raise MomoError("controller-start", str(exc)) from exc
    while True:
        observed = X._read(path)
        if not observed:
            raise MomoError("controller-start", "missing native launch receipt")
        receipt = observed
        if receipt["ready"]:
            break
        if receipt["phase"] == "failed" or proc.poll() is not None or time.time() >= receipt["deadline"]:
            with X._controller_lock(run):
                doc = X._controller_doc(run)
                current = doc.get("native") or {}
                if current.get("launch_id") == launch_id and current["phase"] == "starting":
                    current.update(phase="failed", reason="startup expired or process exited")
                    if (doc.get("lease") or {}).get("owner") == current["owner"]:
                        doc["lease"] = None
                    record(run, doc, current)
                if current.get("launch_id") == launch_id and current["ready"]:
                    receipt = current
                    break
            raise MomoError("controller-start", (X._read(path) or {}).get("reason", "startup failed"))
        time.sleep(0.05)
    if not wait:
        return dict(result="ok", action="launched", receipt=receipt)
    try:
        proc.wait(timeout=wait_timeout)
    except subprocess.TimeoutExpired:
        return dict(
            result="in-progress",
            reason="caller-wait-timeout",
            **X.wait_progress(pl),
            receipt={**receipt, "wait_expiry": "caller-wait-timeout"},
        )
    final = X._read(path)
    if not final:
        raise MomoError("controller-start", "missing native completion receipt")
    receipt = final
    return {
        **X.wait_progress(pl),
        **receipt.get("outcome", {"result": "failed", "reason": "controller exited"}),
        "receipt": receipt,
    }


def drive(ctl, sessions, receipt):
    while True:
        try:
            return _drive_until_parked(ctl, sessions, receipt)
        except MomoError as exc:
            if exc.code != "service-parked":
                raise


def _drive_until_parked(ctl, sessions, receipt):
    from .supervision import park, state_for

    while True:
        park(ctl)
        with X._controller_lock(ctl.run):
            state = state_for(ctl.run)
        if state and state["desired"] == "draining":
            # A completed worker may have left its reply before acceptance was fenced.
            # Re-enter only the pinned dispatch, bypassing automatic plan progression.
            PB.discard_read_view()
            ctl.worker = X.AcpxWorker(sessions, receipt["worker_timeout"])
            try:
                ctl.dispatch(state["drain_attempt"], receipt["launch_id"])
            finally:
                ctl.worker = None
            continue
        out = ctl.controller_step()
        if out["result"] == "blocked-human" and out.get("interventions"):
            out.setdefault("reason", out["interventions"][0].get("reason") or out["interventions"][0]["hook"])
        if out.get("foreground"):
            out.setdefault("reason", out["foreground"]["action"])
        if out["result"] != "work-ready":
            return out
        decision = out.get("decision") or {}
        PB.discard_read_view()
        if not isinstance(decision, dict):
            raise MomoError("controller-decision", "decision must be an object")
        if decision.get("action") == "dispatch" and decision.get("attempt"):
            ctl.worker = X.AcpxWorker(sessions, receipt["worker_timeout"])
            try:
                ctl.dispatch(decision["attempt"], receipt["launch_id"])
            finally:
                ctl.worker = None
        elif decision.get("action") == "close" and decision.get("owner"):
            ctl.close_owner(decision["owner"])
        else:
            raise MomoError("controller-decision", "invalid controller decision")


def child(plan, run_id, launch_id, site, project=None, given_path=None, run_dir=None, project_given=None):
    pd = G.PlanDir(
        Path(plan),
        project_root=Path(project) if project else None,
        given_path=Path(given_path) if given_path else None,
        given_project_root=Path(project_given) if project_given else None,
    )
    run = pd.run(run_id)
    if run_dir is not None and run.path != Path(run_dir):
        raise MomoError("controller-pin", "the selected run moved before the controller could start")
    ctl = None
    outcome = {"result": "failed", "reason": "startup failed"}
    try:
        sys.path.insert(0, site)
        with X.launch_guard(run, wait_seconds=START_TIMEOUT), X._controller_lock(run):
            receipt = X._controller_doc(run)["native"]
            from .observer_control import check_generation

            check_generation(run, receipt.get("control_generation", 0))
            if (
                receipt["launch_id"] != launch_id
                or receipt["pid"] != os.getpid()
                or receipt["phase"] != "starting"
            ):
                return
            if receipt.get("service_ticket"):
                from .service_launch import authority_locked

                authority_locked(run, receipt["service_ticket"], receipt=receipt)
        pim = G.binding({})
        G.resume(run.plan, pim, run_id)
        if G.binding_drift(pim, run.path):
            raise MomoError("binding-drift", "pinned binding changed")
        with G.open_run_store(pim, run) as store:
            if (
                store.store_identity()["store_id"] != receipt["store_uuid"]
                or run.meta["store"]["store_uuid"] != receipt["store_uuid"]
            ):
                raise MomoError("store-mismatch", "store identity changed")
            pl = P.Planner(run, pim, store)
            pl.control_generation = receipt.get("control_generation", 0)
            if pl.validated_subject() != pl.latest()["digest"]:
                raise MomoError("plan-not-validated", "revision requires validation")
            workspace = Path(receipt["workspace"])
            pl.sync_workspace = receipt.get("workspace_given", workspace)
            sessions = X.Sessions(
                run, agent=receipt["agent"], model=receipt["model"], cwd=workspace, exe=receipt["exe"]
            )
            ctl = X.Controller(pl, workspace, None, owner=receipt["owner"], ttl=receipt["ttl"])
            ctl.native_id = launch_id
            PB.discard_read_view()
            with X.launch_guard(run), X._controller_lock(run):
                from .service_launch import authority_locked

                authority_locked(run, receipt.get("service_ticket"), receipt=receipt)
                ctl.acquire()
                doc = X._controller_doc(run)
                ctl._require_lease(doc, time.time())
                if doc["native"] != receipt or time.time() >= receipt["deadline"]:
                    raise MomoError("controller-fenced", "startup reservation expired")
                receipt.update(ready=True, token=ctl.token, phase="running", supervision_capable=True)
                doc["phase"] = "running"
                record(run, doc, receipt)
                if ticket := receipt.get("service_ticket"):
                    from .service_policy import reconcile

                    if not reconcile(run, ticket["scope"][0]):
                        raise MomoError("service-fenced", "lost startup reservation")
            with ctl._keepalive():
                ctl.recover_native(sessions)
                outcome = drive(ctl, sessions, receipt)
    except Exception as exc:
        if (
            isinstance(exc, MomoError)
            and exc.code in ("controller-fenced", "result-conflict", "controller-busy")
            and ctl
            and ctl.token is not None
        ):
            X.denials.record(run, "execute", exc.code, native=launch_id)
        outcome = {
            "result": "blocked-human"
            if isinstance(exc, MomoError) and exc.code == "controller-busy"
            else "failed",
            **(
                {"attempt": exc.detail["attempt"]}
                if isinstance(exc, MomoError) and "attempt" in exc.detail
                else {}
            ),
            "reason": getattr(exc, "code", type(exc).__name__),
            "message": str(exc),
        }
    finally:
        finish(run, launch_id, ctl, outcome)


def finish(run, launch_id, ctl, outcome):
    with X._controller_lock(run):
        doc = X._controller_doc(run)
        current = doc.get("native") or {}
        if (
            current.get("launch_id") == launch_id
            and current.get("pid") == os.getpid()
            and current["phase"] in ("starting", "running")
        ):
            if current.get("service_ticket") and (not ctl or ctl.token is None):
                # An unclaimed process has no authority to publish a terminal outcome.
                return
            if ctl and ctl.token is not None:
                try:
                    ctl._require_lease(doc, time.time())
                except MomoError:
                    return
                doc["lease"] = None
            current.update(
                phase=outcome["result"],
                outcome=outcome,
                reason=outcome.get("reason")
                or (outcome.get("foreground") or {}).get("action")
                or ("operator-decision" if outcome["result"] == "blocked-human" else None),
            )
            doc["phase"] = current["phase"]
            record(run, doc, current)
