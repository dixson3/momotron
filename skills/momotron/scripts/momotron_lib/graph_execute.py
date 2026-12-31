# Copyright (c) 2026 James Dixson (dixson3). MIT License.
"""Execution of a validated graph plan: controller, worker and foreground observer
(momotron-graph-runtime: ``execute``).

Roles
-----
* **Controller** — the sole execution decision maker of a run. It holds the run's controller
  lease (a fencing token, as in ``supervisor``), writes a heartbeat to
  ``runs/<id>/controller.json``, selects eligible **leaf** work (epics are containers), invokes
  its process (``Pim.invoke``, hook ``work``: the task's ``:process``, else the bundled
  ``plan-task``), claims each step, dispatches agent steps to the worker and tool steps to the
  bundled tools, verifies declared artifacts, submits checked results, runs the sealed
  completion hooks once the owner's work and children are finished, then requests the guarded
  close. Every graph mutation goes through Momotron and pim.
* **Worker** — receives one attempt-scoped packet (``packet.json``) and returns a result
  (``result.json``). In production it is a named, persistent acpx session per plan run
  (:class:`Sessions`); tests may supply any callable.
* **Observer** — a foreground verb (``momotron graph observe``) that reads the controller
  heartbeat, the graph state and outstanding intervention requests; answers go through
  ``momotron graph answer`` against the request id and generation.

Attempt identity and replay
---------------------------
Before a result is sent to pim, the attempt id, occurrence, outcome and ``result_sha256`` are
persisted in ``attempts/<attempt>/pending.json``; pim's acknowledgement is written to
``ack.json`` afterwards. A controller that restarts first settles every pending submission
without an acknowledgement by re-sending the identical result, which pim acknowledges as
``replayed`` without a second write. A claimed step left running by a crash is re-driven with
the same attempt (tool steps re-run under their stable operation key, so a write is applied
once). A repeated identical worker reply is acknowledged as replayed; a different reply for an
accepted attempt is refused (``pim-result-conflict``).

Interventions
-------------
Progress is automatic on valid checks and permitted actions. A policy ``gates`` entry requires a
human decision (``at`` ``start`` or ``close``) for selected owners; exhaustion of a work or hook
run pauses its owner. Each request is persisted in the graph (``momotron-intervention``) before
anything waits on it, so a disconnected observer recovers it. Only the affected owner (and its
dependents, through pim readiness) pauses; unrelated work proceeds.
"""

from __future__ import annotations

import contextlib
import datetime as _dt
import fcntl
import fnmatch
import functools
import hashlib
import hmac
import json
import math
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any, NamedTuple, NoReturn

from . import entry_argv
from . import graph_denials as denials
from . import graph_layout as G
from . import graph_planning as P
from . import graph_policy as Y
from . import graph_rewrites as rewrites
from . import graph_secrets as secrets
from . import graph_tools as T
from . import ledger as L
from . import okf_proposal as Q
from . import okf_review as R
from . import pim_backend as PB
from . import sessions as S
from . import worker_recovery as recovery
from .errors import MomoError
from .worker_deadline import (
    Deadline,
    activity,
    boot,
    independent,
    process_identity,
    process_state,
    read_record,
)

WORK_HOOK = "work"
FORMAT_OUTPUT_LINES = 5  # lines of a failing formatter's output quoted in the failure reason
WORK_PROCESS = "plan-task"
GATE_HOOK, EXHAUSTED_HOOK = "decision", "exhausted"
EXEC_HOOKS = (GATE_HOOK, EXHAUSTED_HOOK)
CONTROLLER_FILE = "controller.json"
CONTROLLER_SCHEMA = "momotron-graph-controller/1"
SESSION_SCHEMA = "momotron-graph-session/1"
PENDING_SCHEMA = "momotron-graph-pending/1"
ROLES = ("controller", "worker")
WORKER, CONTROLLER = "worker", "controller"
CRASH_ENV = "MOMOTRON_EXEC_CRASH"  # test fault injection: <point>:<element>[:<owner>]
CRASH_POINTS = ("after-claim", "before-submit", "after-submit")
CONTROLLER_PROCESS = "plan-controller"  # carries the pinned controller role
CONTROLLER_ROLE = "agents/controller.md"
CONTROLLER_PACKET_SCHEMA = "momotron-graph-controller-packet/1"
PROMPT_ROLE_ENV = "MOMOTRON_PROMPT_ROLE"  # set on every prompt Momotron issues (controller|worker)
PROMPT_PARENT_ENV = "MOMOTRON_PROMPT_PARENT"  # who issued it: execute | dispatch:<attempt>


class Deferred(Exception):  # noqa: N818 - a control-flow signal, not an error
    """A decision the controller agent must act on through a Momotron verb (dispatch, close)."""

    def __init__(self, decision: dict):
        super().__init__(decision.get("action"))
        self.decision = decision


def _now() -> str:
    return _dt.datetime.now(_dt.UTC).isoformat(timespec="seconds")


def _slug(s: str, n: int) -> str:
    return (re.sub(r"[^A-Za-z0-9]+", "-", s).strip("-")[:n].strip("-")) or "x"


def _crash(point: str, element: str, owner: str | None) -> None:
    """Fault injection for restart tests: exit abruptly (no cleanup) at a named point."""
    spec = os.environ.get(CRASH_ENV)
    if not spec:
        return
    parts = spec.split(":")
    if parts[0] != point or parts[1] != P._local(element):
        return
    if len(parts) > 2 and parts[2] != owner:
        return
    os._exit(70)


# ------------------------------------------------------------------------- sessions


class Sessions:
    """Named, persistent acpx controller and worker sessions of one plan run. Names derive from
    the plan, the run id, the store identity and the role, so two runs (or reruns) never share a
    session and the controller and worker never share one. Receipts (name, native ids reported
    by acpx, creation time, host) are written to ``runs/<id>/sessions/<role>.json``."""

    def __init__(
        self,
        run: G.Run,
        *,
        exe: str = "acpx",
        agent: str = "claude",
        cwd: Path | None = None,
        model: str | None = None,
    ):
        self.run, self.exe, self.agent, self.model = run, exe, agent, model
        self.cwd = Path(cwd or run.plan.project_root).resolve()
        self.dir = run.path / "sessions"

    def name(self, role: str) -> str:
        if role not in ROLES:
            raise MomoError("usage", f"session role must be one of {ROLES}")
        key = "\0".join([self.run.plan.name, self.run.run_id, self.run.meta["store"]["store_uuid"], role])
        digest = hashlib.sha256(key.encode()).hexdigest()[:16]
        return f"momo-{_slug(self.run.plan.name, 20)}-{self.run.run_id}-{role}-{digest}"

    def _base(self) -> list[str]:
        base = [shutil.which(self.exe) or self.exe, "--cwd", str(self.cwd)]
        return [*base, "--model", self.model] if self.model else base

    def _show(self, name: str) -> dict | None:
        PB.discard_read_view()
        p = subprocess.run(
            [*self._base(), "--format", "json", self.agent, "sessions", "show", name],
            capture_output=True,
            text=True,
            timeout=60,
        )
        if p.returncode != 0:
            return None
        try:
            return json.loads(p.stdout)
        except ValueError:
            return None

    def receipt(self, role: str) -> dict | None:
        return _read(self.dir / f"{role}.json")

    def ensure(self, role: str) -> dict:
        """Reuse the role's session when acpx still has it, else create it; record the receipt."""
        from .observer_control import capture_generation, check_generation

        generation = capture_generation(self.run)
        if shutil.which(self.exe) is None:
            raise MomoError("adapter-unavailable", f"{self.exe} is not installed")
        name = self.name(role)
        show = self._show(name)
        created = False
        if show is None:
            PB.discard_read_view()
            p = subprocess.run(
                [*self._base(), self.agent, "sessions", "new", "-s", name],
                capture_output=True,
                text=True,
                timeout=120,
            )
            if p.returncode != 0:
                raise MomoError("session-create-failed", f"acpx could not create {name}: {p.stderr[-300:]}")
            show, created = self._show(name), True
        prior = self.receipt(role) or {}
        rec = {
            "schema": SESSION_SCHEMA,
            "role": role,
            "session_name": name,
            "plan": self.run.plan.name,
            "run_id": self.run.run_id,
            "store_uuid": self.run.meta["store"]["store_uuid"],
            "agent": self.agent,
            "cwd": str(self.cwd),
            "native": S.native_view(show),
            "created_at": prior.get("created_at") if not created and prior else _now(),
            "reused": not created,
            "host": platform.node(),
        }
        with _controller_lock(self.run):
            check_generation(self.run, generation)
            L.atomic_write(
                self.dir / f"{role}.json", (json.dumps(rec, indent=1, sort_keys=True) + "\n").encode()
            )
        return rec

    def _prompt_argv(self, role: str, prompt_file: Path, timeout: int) -> list[str]:
        return [
            *self._base(),
            "--format",
            "json",
            "--approve-all",
            "--non-interactive-permissions",
            "deny",
            "--timeout",
            str(timeout),
            self.agent,
            "prompt",
            "-s",
            self.name(role),
            "-f",
            str(prompt_file),
        ]

    def _note(self, role: str, parent: str, prompt_file: Path, **kw: Any) -> None:
        """Append one prompt event to ``runs/<id>/sessions/prompts.jsonl`` (ordered evidence)."""
        self.dir.mkdir(parents=True, exist_ok=True)
        ev = {
            "at": _now(),
            "role": role,
            "session": self.name(role),
            "parent": parent,
            "prompt": str(prompt_file),
            **kw,
        }
        try:
            with (self.dir / "prompts.jsonl").open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(ev, sort_keys=True) + "\n")
        except OSError as exc:
            raise MomoError("prompt-record-error", "cannot append prompt event") from exc

    @staticmethod
    def _env(role: str, parent: str) -> dict:
        return {**os.environ, PROMPT_ROLE_ENV: role, PROMPT_PARENT_ENV: parent}

    def prompt(
        self, role: str, prompt_file: Path, timeout: int, parent: str = "dispatch", deadline=None
    ) -> subprocess.CompletedProcess:
        """Prompt a session and wait for its turn to end (the worker, from ``dispatch``)."""
        self._note(role, parent, prompt_file, event="prompt")
        PB.discard_read_view()
        argv = self._prompt_argv(role, prompt_file, timeout)
        if deadline is not None:
            rc = deadline.run_prompt(argv, str(self.cwd), self._env(role, parent), timeout)
            return subprocess.CompletedProcess([], rc, "", "")
        return subprocess.run(
            argv,
            capture_output=True,
            text=True,
            timeout=timeout,
            cwd=str(self.cwd),
            env=self._env(role, parent),
        )

    def launch(self, role: str, prompt_file: Path, timeout: int, log: Path, parent: str) -> subprocess.Popen:
        """Start a prompt detached (the controller, from ``execute``); its output goes to ``log``."""
        try:
            fh = log.open("ab")  # noqa: SIM115 - closed after spawning the detached child
        except OSError as exc:
            raise MomoError("prompt-record-error", "cannot open controller log") from exc
        try:
            from .observer_shutdown import launch

            proc = launch(
                self.run,
                "controller-prompt",
                lambda: subprocess.Popen(
                    self._prompt_argv(role, prompt_file, timeout),
                    cwd=str(self.cwd),
                    stdin=subprocess.DEVNULL,
                    stdout=fh,
                    stderr=subprocess.STDOUT,
                    start_new_session=True,
                    env=self._env(role, parent),
                ),
                turn=prompt_file.parent.name,
            )
        finally:
            fh.close()
        self._note(role, parent, prompt_file, event="launch", pid=proc.pid)
        return proc


class AcpxWorker:
    """The worker: prompts the run's worker session with one attempt-scoped packet and reads the
    result it writes. A missing or unreadable result is reported as a failed result (the attempt
    fails and pim's rework budget decides)."""

    def __init__(self, sessions: Sessions, timeout: int = 1800):
        self.sessions, self.timeout = sessions, timeout
        self.deadline: Deadline | None = None

    def __call__(self, packet: dict) -> dict:
        Q.reject_dispatch(packet)
        adir = Path(packet["result_path"]).parent
        pf = adir / "packet.json"
        if _bound_packet(self.sessions.run, packet["attempt"]) != packet:
            raise MomoError("result-conflict", "packet changed before worker prompt")
        from .worktree import verify

        verify(self.sessions.run, self.sessions.cwd)
        with _controller_lock(self.sessions.run):
            from .service_launch import check_handoff

            scope = check_handoff(self.sessions.run, packet["attempt"])
        receipt = self.sessions.ensure(WORKER)
        challenge = uuid.uuid4().hex
        deadline = self.deadline
        with deadline.guard() if deadline else contextlib.nullcontext():
            if _bound_packet(self.sessions.run, packet["attempt"]) != packet:
                raise MomoError("result-conflict", "worker packet changed during session setup")
            if _read(pf) != packet:
                T._write_json(pf, packet)
            prompt = adir / "prompt.md"
            prompt.write_text(
                "You are the worker session of a Momotron graph run.\n"
                f"Read the context packet at: {adir / 'packet.json'}\n"
                "Follow its role or instructions, work only in its workspace, and when you are done "
                f"write the result JSON to: {packet['result_path']}\n"
                f"Include these top-level fields outside outputs: worker_version=1 (integer), "
                f"attempt={packet['attempt']}, challenge={challenge}. "
                "For synchronous work set ownership=direct to attest you used no delegates, closed all "
                "artifact writes and publish this reply as your final write. For delegated work set "
                "ownership=delegated and have the last writer close all writes and write the exact "
                f"token {challenge} without newline to {adir / 'worker-writer.done'} after the reply.",
                encoding="utf-8",
            )
        if deadline:
            deadline.session = receipt
            deadline.challenge = challenge
            deadline.service_scope = scope
        verify(self.sessions.run, self.sessions.cwd)
        p = self.sessions.prompt(
            WORKER, prompt, self.timeout, parent=f"dispatch:{packet['attempt']}", deadline=deadline
        )
        _safe_attempt(self.sessions.run, packet["attempt"])
        if deadline and deadline.expired():
            deadline.observe_result(Path(packet["result_path"]))
            if deadline.expired():
                return deadline.failure()
        with deadline.guard() if deadline else contextlib.nullcontext():
            (adir / "worker.log").write_text(f"acpx exit {p.returncode}\n", encoding="utf-8")
        try:
            reply = rewrites.live_json(self.sessions.run.path, Path(packet["result_path"]))
            if reply is not None:
                return reply
        except (OSError, ValueError):
            pass
        return {"status": "failed", "summary": f"the worker wrote no result (acpx exit {p.returncode})"}


# --------------------------------------------------------------------------- driver


def _packet_identity(packet):
    return hashlib.sha256(T.canonical(packet)).hexdigest()


def _safe_attempt(run, attempt):
    directory = run.path / "attempts" / _require_attempt(attempt)
    if directory.resolve() != run.path.resolve() / "attempts" / attempt:
        raise MomoError("result-conflict", "attempt directory redirected", attempt=attempt)
    for name in (
        "packet.json",
        "result.json",
        "pending.json",
        "ack.json",
        "worker-writer.done",
        "worker-deadline.json",
        "worker-completion.json",
        "native-submission.json",
        "attempt.json",
        "prompt.md",
        "worker.log",
    ):
        path = directory / name
        if os.path.lexists(path) and (path.is_symlink() or not path.is_file() or path.stat().st_nlink != 1):
            raise MomoError("result-conflict", "unsafe attempt destination", attempt=attempt)
    return directory


def _bound_packet(run, attempt, *, doc=None):
    directory = _safe_attempt(run, attempt)
    doc = _controller_doc(run) if doc is None else doc
    try:
        packet = rewrites.live_packet(run, directory / "packet.json")
    except (OSError, ValueError, RecursionError) as exc:
        raise MomoError("result-conflict", "unreadable dispatch packet", attempt=attempt) from exc
    if packet is not None and not isinstance(packet, dict):
        raise MomoError("result-conflict", "invalid dispatch packet", attempt=attempt)
    digest = (doc.get("issued_packets") or {}).get(attempt)
    if not digest:
        if doc.get("mode") in ("agent", "native") and not Q.protected(packet):
            raise MomoError("controller-busy", "worker packet has no issuance proof", attempt=attempt)
        return packet
    if (
        not packet
        or _packet_identity(packet) != digest
        or packet.get("attempt") != attempt
        or packet.get("run_id") != run.run_id
        or packet.get("result_path") != str(directory / "result.json")
    ):
        raise MomoError("result-conflict", "issued packet changed", attempt=attempt)
    return packet


def _current_worker(pl, attempt, packet):
    PB.discard_read_view()
    actor = packet.get("actor") or WORKER
    pr = T.ProcRun(packet["pid"], packet["process_run"], packet["namespace"])
    row = pl._disp(actor).require_current(pr, packet["occurrence"], attempt)
    claim = row["attempts"][-1]
    if (
        packet["namespace"] != pl._ns(pr.pid)
        or row["element"] != packet["element"]
        or claim.get("actor") != actor
        or claim.get("status") != "running"
        or row["status"] != "running"
    ):
        raise MomoError("result-conflict", "worker claim changed", attempt=attempt)


class Driver:
    """Drives one process run: gateways and tool steps automatically, agent steps through the
    supplied agent. Every result is persisted (attempt id + result digest) before it is sent to
    pim, and a step left running by a crash is re-driven with its same attempt."""

    controller: Controller
    raw_workspace: str | Path
    sync_context: dict[str, str | int]

    def __init__(
        self,
        pl: P.Planner,
        workspace: Path,
        agent: Callable[[dict], Any] | None,
        owner: str | None = None,
        *,
        deliver: Callable[[str, dict, str | None], None] | None = None,
    ):
        self.pl, self.workspace, self.agent, self.owner = pl, Path(workspace).resolve(), agent, owner
        self.deliver = deliver

    def drive(
        self,
        pr: T.ProcRun,
        *,
        params: Callable[[dict], dict] | None = None,
        extra: dict | None = None,
        agent_actor: str = WORKER,
    ) -> dict:
        steps = 0
        for _ in range(P.MAX_STEPS):
            d = self.pl._disp(P.MOMOTRON)
            show = d.show(pr)
            p = params(show) if params else {}
            if pr.pid == Q.PID:
                self.sync_inputs = R.reserved(show)
            running = [o for o in show["occurrences"] if o.get("status") == "running" and o.get("attempts")]
            if running:  # claimed before a crash: settle or re-drive the same attempt
                o = running[0]
                attempt = o["attempts"][-1]["attempt"]
                pending = rewrites.live_json(
                    self.pl.run.path, self.pl.run.path / "attempts" / attempt / "pending.json"
                )
                if pending is not None:
                    if pending.get("attempt") != attempt:
                        raise MomoError("result-conflict", "pending attempt changed", attempt=attempt)
                    if o["element"] == "okf-sync#sync/finish":
                        with self.controller._keepalive(), self.controller._lease_guard():
                            _send(self.pl, pending, owner=self.owner, workspace=self.raw_workspace)
                    else:
                        directory = self.pl.run.path / "attempts" / attempt
                        with _recovery_lock(directory), self.controller._lease_guard():
                            _send(self.pl, pending, owner=self.owner)
                else:
                    row = {**d.row(pr, o["occurrence"]), "kind": o.get("kind")}
                    self._step(pr, row, attempt, p, extra, agent_actor)
                steps += 1
                continue
            acts = show["actionable"]
            if not acts:
                break
            self._step(pr, acts[0], None, p, extra, agent_actor)
            steps += 1
        return {"steps": steps}

    def _step(self, pr, row, attempt, params, extra, agent_actor):
        ctl = getattr(self, "controller", None)
        with ctl._lease_guard() if ctl else contextlib.nullcontext():
            issued = self._issue(pr, row, attempt, params, extra, agent_actor)
        if callable(issued):
            with ctl._keepalive() if ctl else contextlib.nullcontext():
                issued()
        elif issued is not None:
            attempt, packet = issued
            assert self.deliver is not None
            self.deliver(attempt, packet, self.owner)

    def _deliver_agent(self, packet, attempt):
        ctl = getattr(self, "controller", None)
        assert self.agent is not None
        reply = self.agent(packet)
        with ctl._lease_guard() if ctl else contextlib.nullcontext():
            accept_reply(self.pl, attempt, reply, self.owner)

    def _run_tool(self, dispatcher, step, attempt):
        from .supervision import require_effect

        with _controller_lock(self.pl.run):
            require_effect(self.pl.run, attempt)
        ctl = getattr(self, "controller", None)
        if ctl:
            with ctl._lease_guard():
                dispatcher.require_current(step.pr, step.occurrence, attempt)
            dispatcher.effect_guard = ctl._lease_guard
        dispatcher.effect_attempt = attempt
        outcome = dispatcher.execute(step, attempt)
        with ctl._lease_guard() if ctl else contextlib.nullcontext():
            _crash("after-effect", step.element, self.owner)
            submit(
                self.pl,
                step.pr,
                step.occurrence,
                attempt,
                outcome,
                dispatcher.claimant,
                self.owner,
                step.element,
                workspace=dispatcher.raw_workspace if step.pr.pid == Q.PID else None,
            )

    def _issue(
        self,
        pr: T.ProcRun,
        row: dict,
        attempt: str | None,
        params: dict,
        extra: dict | None,
        agent_actor: str,
    ) -> tuple[str, dict] | Callable[[], None] | None:
        d = self.pl._disp(P.MOMOTRON, self.workspace, params)
        if pr.pid == "okf-sync":
            d.sync_context = getattr(self, "sync_context", None)
            d.sync_inputs = getattr(self, "sync_inputs", None)
            d.sync_owner = self.owner
            d.raw_workspace = getattr(self, "raw_workspace", self.workspace)
        from .supervision import require_effect

        with _controller_lock(self.pl.run):
            require_effect(self.pl.run, attempt)
        if row.get("kind") not in (None, "task"):  # a gateway: pim routes on the previous outputs
            if attempt is None:
                _recheck(self.pl.run)
                with _controller_lock(self.pl.run):
                    require_effect(self.pl.run)
                    d.claim(pr, row["occurrence"])
            _recheck(self.pl.run)
            self.pl._call(
                "run-complete",
                d._h(pr.namespace).run,
                "run",
                {"op": "complete", "target": row["occurrence"]},
                by=P.MOMOTRON,
            )
            return
        if row["element"] == "okf-sync#sync/finish" and attempt is not None:
            from . import okf_finish as F

            with self.controller._keepalive(), self.controller._lease_guard():
                try:
                    step = d.resolve(pr, row)
                except F.Restored as restored:
                    submit(
                        self.pl,
                        pr,
                        row["occurrence"],
                        attempt,
                        T.Outcome("fail", reason=str(restored)),
                        d.claimant,
                        self.owner,
                        row["element"],
                        workspace=self.raw_workspace,
                    )
                    raise R.Waiting(
                        dict(
                            hook="okf-reconciled",
                            request_id=attempt,
                            review_path="Start a fresh sync with revised inputs",
                        )
                    ) from None
        else:
            step = d.resolve(pr, row)
        if step.kind == "tool":
            if (
                attempt is not None
                and getattr(self, "controller", None)
                and self.controller.native_id
                and (self.pl.run.path / "attempts" / attempt / "native-effect").exists()
            ):
                raise MomoError(
                    "controller-busy", f"inspect attempt {attempt}: tool effects unconfirmed", attempt=attempt
                )
            if attempt is None:
                _recheck(self.pl.run)
                with _controller_lock(self.pl.run):
                    require_effect(self.pl.run)
                    attempt = str(d.claim(pr, step.occurrence)["attempt"])
                _crash("after-claim", step.element, self.owner)
            ctl = getattr(self, "controller", None)
            finishing = step.element == "okf-sync#sync/finish"
            if ctl and not finishing and _controller_doc(self.pl.run).get("mode") in ("native", "agent"):
                directory = _safe_attempt(self.pl.run, attempt)
                if (directory / "native-effect").exists():
                    raise MomoError("controller-busy", "inspect incomplete tool effect", attempt=attempt)
                directory.mkdir(exist_ok=True, parents=True)
                ctl.pin_claim(attempt, self.owner, tool=True)
                d.effect_marker = directory / "native-effect"
            if ctl and not finishing:
                return functools.partial(self._run_tool, d, step, attempt)
            self._run_tool(d, step, attempt)
            return
        ad = self.pl._disp(agent_actor, self.workspace, params)
        if attempt is None:
            _recheck(self.pl.run)
            with _controller_lock(self.pl.run):
                require_effect(self.pl.run)
                attempt = str(ad.claim(pr, step.occurrence)["attempt"])
            if pr.pid != Q.PID and getattr(self, "controller", None):
                self.controller.pin_claim(attempt, self.owner)
            _crash("after-claim", step.element, self.owner)
        if pr.pid == Q.PID:
            raise Deferred(Q.pause(ad, step, attempt, self.owner))
        packet_path = _safe_attempt(self.pl.run, attempt) / "packet.json"
        doc = _controller_doc(self.pl.run)
        if attempt in doc.get("issued_packets", {}):
            packet = _bound_packet(self.pl.run, attempt, doc=doc)
        elif (
            packet_path.with_name("agent-worker").exists()
            or packet_path.with_name("native-worker").exists()
            or (_controller_doc(self.pl.run).get("worker_starts", {}).get(attempt) or {}).get("native_launch")
        ):
            if not packet_path.is_file():
                raise MomoError(
                    "controller-busy", f"inspect attempt {attempt}: missing packet", attempt=attempt
                )
            packet = rewrites.live_packet(self.pl.run, packet_path)
            if packet is None:
                raise MomoError("result-conflict", "missing native worker packet")
        else:
            packet = ad.agent_packet(step, attempt)
            from .observer_control import capture_generation

            packet["control_generation"] = getattr(self.pl, "control_generation", None)
            if packet["control_generation"] is None:
                packet["control_generation"] = capture_generation(self.pl.run)
            packet.update(
                pid=pr.pid,
                namespace=pr.namespace,
                actor=agent_actor,
                workspace=str(self.workspace),
                upstream={
                    P._local(o["element"]): P._accepted_outputs(o)
                    for o in ad.show(pr)["occurrences"]
                    if o.get("kind") == "task" and P._accepted_outputs(o) is not None
                },
                plan_notes=self.pl.revision_notes(),  # nonblocking findings kept at plan acceptance
                **(extra or {}),
            )
            if getattr(self, "controller", None):
                self.controller.pin_packet(attempt, packet)
            _recheck(self.pl.run)
            T._write_json(packet_path, packet)
        if packet is None:
            raise MomoError("result-conflict", "missing worker packet")
        if self.agent is None:  # the controller agent dispatches it (`graph dispatch`)
            raise Deferred(
                {
                    "action": "dispatch",
                    "attempt": attempt,
                    "owner": self.owner,
                    "hook": (extra or {}).get("hook") or WORK_HOOK,
                    "element": step.element,
                    "packet": str(ad.attempt_dir(attempt) / "packet.json"),
                }
            )
        if self.deliver is None:
            PB.discard_read_view()
            return functools.partial(self._deliver_agent, packet, attempt)
        return attempt, packet


def formatter_matches(entry, rels):
    """The formatter selection rule shared with the sync refusal check."""
    return [
        rel
        for rel in rels
        if Path(rel).parts[:1] != (".momotron",)
        and any(fnmatch.fnmatchcase(Path(rel).name, pat) for pat in entry["match"])
    ]


def format_artifacts(pl: P.Planner, ws: Path, rels: list[str]) -> list[dict]:
    """Run the formatters of the plan project's policy (``format`` key) on declared artifacts,
    before their digests are taken. Each entry runs once, in the workspace, on the artifacts its
    patterns match by file name; files under ``.momotron/`` are plan data and are never passed.
    Returns one record per entry that ran. A formatter that cannot be started or times out is a
    configuration problem: ``formatter-unavailable`` is raised and nothing has been persisted."""
    doc, source = Y.Policy(pl).load()
    records = []
    for i, entry in enumerate(doc.get("format") or []):
        files = formatter_matches(entry, rels)
        if not files:
            continue
        before = {rel: T.sha256_file(ws / rel) for rel in files}
        argv = [*entry["command"], *files]
        PB.discard_read_view()
        try:
            from .observer_control import check_generation

            with _controller_lock(pl.run):
                check_generation(pl.run, pl.control_generation)
                _recheck(pl.run)
                from .observer_shutdown import launch

                proc = launch(
                    pl.run,
                    "formatter",
                    lambda argv=argv: subprocess.Popen(
                        argv, cwd=str(ws), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True
                    ),
                    turn=f"format-{i}",
                )
            with proc:
                try:
                    stdout, stderr = proc.communicate(timeout=entry.get("timeout", Y.FORMAT_TIMEOUT))
                except BaseException:
                    proc.kill()
                    proc.wait()
                    raise
            with _controller_lock(pl.run):
                check_generation(pl.run, pl.control_generation)
                _recheck(pl.run)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise MomoError(
                "formatter-unavailable",
                f"the formatter format[{i}] of {source['source']} could not be run ({exc}). Nothing was "
                "accepted; fix the policy or install the formatter and send the same reply again.",
                entry=i,
                command=entry["command"],
            ) from exc
        output = (stdout + stderr).strip().splitlines()
        records.append(
            {
                "entry": i,
                "command": entry["command"],
                "files": files,
                "exit": proc.returncode,
                "changed": [
                    rel for rel in files if not (ws / rel).is_file() or T.sha256_file(ws / rel) != before[rel]
                ],
                "policy_sha256": source["sha256"],
                **({"output": output[:FORMAT_OUTPUT_LINES]} if proc.returncode else {}),
            }
        )
    return records


def _outcome(
    pl: P.Planner, packet: dict, reply: Any, *, formatting: bool = False, legacy_artifacts: bool = False
) -> T.Outcome:
    """Validate a worker reply; declared artifacts must exist inside the workspace and are
    recorded with their sha256 in the result (part of its digest). With ``formatting`` (the
    first acceptance of an attempt) the configured formatters run before the digests are taken,
    so the accepted digest is of the formatted bytes."""
    Q.reject_dispatch(packet)
    d = pl._disp(packet.get("actor") or WORKER, Path(packet.get("workspace") or pl.run.plan.project_root))
    oc = d.agent_outcome(packet, reply)
    if oc.kind == "complete" and isinstance((oc.outputs or {}).get("artifacts"), list):
        ws = Path(packet["workspace"]).resolve()

        def missing_artifacts(names: list[str]) -> list[str]:
            return [
                name
                for name in names
                if not (ws / name).resolve().is_relative_to(ws) or not (ws / name).is_file()
            ]

        rels = [str(rel) for rel in (oc.outputs or {})["artifacts"]]
        if any(
            (ws / rel).resolve().is_relative_to(pl.run.path.resolve())
            or (ws / rel).is_file()
            and (ws / rel).stat().st_nlink != 1
            for rel in rels
        ):
            raise MomoError(
                "result-conflict", "artifact targets protected run data", attempt=packet["attempt"]
            )
        missing = missing_artifacts(rels)
        if not missing and not legacy_artifacts:
            rels = [
                (ws / rel).resolve().relative_to(ws).as_posix()
                if Path(rel).is_absolute() or ".." in Path(rel).parts
                else rel
                for rel in rels
            ]
        ran = format_artifacts(pl, ws, rels) if formatting and not missing else []
        failed = [r for r in ran if r["exit"]]
        fmt = {"format": ran} if ran else {}
        if ran and not failed:  # a formatter may have removed a file
            missing = missing_artifacts(rels)
        if any((ws / rel).resolve().is_relative_to(pl.run.path.resolve()) for rel in rels):
            raise MomoError(
                "result-conflict", "artifact changed to protected data", attempt=packet["attempt"]
            )
        if missing or failed:
            ev = oc.evidence
            if failed:
                r = failed[0]
                reason = (
                    f"the formatter {' '.join(r['command'])} exited {r['exit']} on {r['files']}: "
                    + " | ".join(r["output"])
                )
            else:
                reason = f"artifacts missing or outside the workspace: {missing}"
            oc = T.Outcome("fail", reason=reason)
            oc.evidence = {**ev, **fmt, "kind": "fail", "reason": oc.reason}
        else:
            digests = {rel: T.sha256_file((ws / rel).resolve()) for rel in rels}
            oc.outputs = {**(oc.outputs or {}), "artifacts": rels}
            oc.result = {**(oc.result or {}), "artifacts": digests}
            oc.evidence = {**oc.evidence, **fmt, "artifacts": digests}
    return T.scan_outcome(oc)


def _reject_owner(run, doc):
    reject_native(doc)
    lease = doc.get("lease") or {}
    if _active_prompt(doc) or (
        lease.get("expires", 0) > time.time()
        and (lease.get("host") != platform.node() or _alive(lease.get("pid")))
    ):
        raise MomoError("controller-busy", "controller owns this run")


@contextlib.contextmanager
def manual_guard(run, *, attempt=None, answer=False):
    from .observer_control import capture_generation, check_generation

    generation = capture_generation(run)
    # Competing answers should observe the winning decision after serialization.
    with launch_guard(run, wait_seconds=2 if answer else 0), _controller_lock(run):
        check_generation(run, generation)
        doc = _controller_doc(run)
        manual_decision = (
            not doc.get("mode")
            and doc.get("phase") == "decided"
            and (doc.get("current") or {}).get("attempt") == attempt
            and attempt
        )
        if not manual_decision:
            _reject_owner(run, doc)
        if not attempt or doc.get("dispatch_attempt") != attempt or recovery.held(run, doc):
            guard_dispatch(run, doc)
        if not attempt and (
            doc.get("phase") == "decided" and doc.get("current") or activity(run, doc, False)
        ):
            raise MomoError("controller-busy", "unresolved controller decision")
        yield


@PB.read_scope()
def submit_worker_reply(pl, attempt, reply):
    with manual_guard(pl.run, attempt=_require_attempt(attempt)):
        return _submit_worker_reply(pl, attempt, reply)


def _submit_worker_reply(pl, attempt, reply):
    """Fence manual submissions with the same attempt lock as dispatch."""
    attempt = _require_attempt(attempt)
    directory = _safe_attempt(pl.run, attempt)
    if not directory.is_dir():
        raise MomoError("unknown-attempt", "attempt directory unavailable")
    with contextlib.ExitStack() as stack:
        try:
            stack.enter_context(_exclusive_lock(directory, blocking=False))
        except BlockingIOError as exc:
            raise MomoError("controller-busy", "attempt is being dispatched") from exc
        from . import graph_record as archive

        if (pl.run.path / archive.RESULT_FILE).is_file():
            return _published_worker_reply(pl, attempt, reply)
        # Foreground proposals are authenticated by their guarded comparison verb.
        # These attempts have no adapter prompt or supervised writer launch.
        if Q.protected(_bound_packet(pl.run, attempt)):
            return accept_reply(pl, attempt, reply)
        controller = _controller_doc(pl.run)
        pin = controller.get("worker_starts", {}).get(attempt) or {}
        if (
            controller.get("mode") in ("agent", "native")
            or independent(pin)
            or (directory / "native-worker").exists()
            or (directory / "agent-worker").exists()
        ):
            _verify_native_reply(pl, attempt, reply)
        if not rewrites.live_json(pl.run.path, directory / "pending.json"):
            deadline = Deadline(
                pl.run,
                attempt,
                directory,
                lambda: _controller_lock(pl.run),
                _controller_doc,
                _write_controller_doc,
            )
            result_path = directory / "result.json"
            if result_path.exists() and rewrites.live_json(pl.run.path, result_path) == reply:
                deadline.observe_result(result_path)
            if deadline.expired():
                reply = deadline.failure()
        return accept_reply(pl, attempt, reply)


def _accepted_digest(pl, accepted):
    status = accepted.get("status")
    if status == "succeeded":
        digest = pl.pim.result_digest("complete", accepted.get("outputs") or {}, accepted.get("result"))
    elif status == "failed":
        digest = pl.pim.result_digest("fail", reason=accepted.get("reason"))
    else:
        digest = None
    return digest


def _published_worker_reply(pl, attempt: str, reply) -> dict:
    """Replay a sealed acknowledgement from the archive and the accepted PIM attempt."""
    from . import graph_record as archive

    run = pl.run.path
    verified = archive.verify(run)
    if verified["problems"]:
        raise MomoError("archive-invalid", "the published run does not verify", problems=verified["problems"])
    directory = f"attempts/{attempt}"
    indexed = {entry["dsn"] for entry in verified["result_doc"]["artifacts"]}
    required = {name: f"file:{directory}/{name}.json" for name in ("pending", "result", "ack")}
    if not set(required.values()) <= indexed:
        raise MomoError("unknown-attempt", f"no sealed reply for attempt {attempt}", attempt=attempt)

    def sealed_record(ref):
        try:
            value = json.loads(archive._resolve(run, ref).read_text())
        except (OSError, ValueError, RecursionError) as exc:
            raise MomoError("archive-invalid", "cannot read sealed worker evidence") from exc
        if not isinstance(value, dict):
            raise MomoError("archive-invalid", "expected a sealed worker record")
        return value

    records = {name: sealed_record(ref) for name, ref in required.items()}
    submitted, _ = secrets.scan_value(reply)
    if submitted != records["result"]:
        index = sealed_record(f"file:{archive.INDEX_REL}")
        original = rewrites.digest((json.dumps(submitted, indent=1, sort_keys=True) + "\n").encode())
        json_sha = rewrites.json_digest(submitted)
        if not any(
            row.get("path") == f"{directory}/result.json"
            and (row.get("original_json_sha256") == json_sha or row.get("original_sha256") == original)
            for row in index.get("redactions", [])
        ):
            raise MomoError("pim-result-conflict", f"different reply for published attempt {attempt}")
    pending, ack = records["pending"], records["ack"]
    pr = T.ProcRun(pending["pid"], pending["process_run"], pending["namespace"])
    occ = pl._disp(pending["claimant"]).occurrence(pr, pending["occurrence"])
    accepted = next((a for a in occ["attempts"] if a["attempt"] == attempt), {})
    digest = _accepted_digest(pl, accepted)
    if pending["attempt"] != attempt or digest is None or digest != pending["result_sha256"]:
        raise MomoError("pim-result-conflict", f"published reply differs from accepted attempt {attempt}")
    return {
        "attempt": attempt,
        "ack": ack.get("ack"),
        "replayed": True,
        "kind": pending["kind"],
        "result_sha256": digest,
        **secrets.report(run, attempt),
    }


def _verify_native_reply(pl, attempt, reply):
    directory = pl.run.path / "attempts" / attempt
    timing = Deadline(
        pl.run, attempt, directory, lambda: _controller_lock(pl.run), _controller_doc, _write_controller_doc
    )
    if timing.data and independent(timing.data):
        timing.verify_native(timing.data)
    else:
        raise MomoError("controller-busy", "worker launch unproven", attempt=attempt)
    if not timing.data or rewrites.live_json(pl.run.path, directory / "result.json") != reply:
        raise MomoError(
            "pim-result-conflict" if (directory / "ack.json").is_file() else "result-conflict",
            f"inspect attempt {attempt}: conflicting worker reply",
            attempt=attempt,
        )


def accept_reply(pl: P.Planner, attempt: str | None, reply: Any, owner: str | None = None) -> dict:
    """Accept a worker reply for an attempt (the controller's only way to take a worker result).
    The reply is validated, persisted with its digest, then submitted; a repeat of the identical
    reply is acknowledged as ``replayed`` without a second write, and a different reply for an
    attempt already accepted is refused (``pim-result-conflict``)."""
    attempt = _require_attempt(attempt)
    adir = pl.run.path / "attempts" / attempt
    packet = _bound_packet(pl.run, attempt)
    if packet is None:
        raise MomoError("unknown-attempt", f"no packet for attempt {attempt}", attempt=attempt)
    if not (adir / "ack.json").exists():
        from .observer_control import check_generation
        from .supervision import require_effect

        with _controller_lock(pl.run):
            require_effect(pl.run, attempt)
            check_generation(
                pl.run, packet.get("control_generation", 1 if pl.run.meta.get("control_version") else 0)
            )
    doc = _controller_doc(pl.run)
    if attempt in doc.get("issued_packets", {}) and doc.get("mode") and not (adir / "pending.json").exists():
        pin = doc.get("worker_starts", {}).get(attempt, {})
        if not independent(pin):
            raise MomoError("controller-busy", "missing launch evidence", attempt=attempt)
        if reply == {"status": "failed", "summary": "worker-timeout"}:
            timing = Deadline(
                pl.run, attempt, adir, contextlib.nullcontext, _controller_doc, _write_controller_doc
            )
            if (
                not timing.data
                or timing.data.get("native_launch")
                or not timing.data.get("retry_released")
                or timing.data.get("expiry") != "worker-timeout"
                or not timing.data.get("writer_stopped_at")
            ):
                raise MomoError("controller-busy", "worker timeout unconfirmed", attempt=attempt)
        else:
            _verify_native_reply(pl, attempt, reply)
    if Q.protected(packet) or Q.is_attempt(pl, attempt):
        return Q.accept(pl, attempt, reply, owner)
    pr = T.ProcRun(packet["pid"], packet["process_run"], packet["namespace"])
    d = pl._disp(packet.get("actor") or WORKER)
    occ = d.occurrence(pr, packet["occurrence"])
    ids = [a["attempt"] for a in occ.get("attempts") or []]
    if attempt not in ids:
        raise MomoError("unknown-attempt", f"{occ['element']} has no attempt {attempt}", attempt=attempt)
    pending = rewrites.live_json(pl.run.path, adir / "pending.json")
    if pending:
        if pending.get("attempt") != attempt:
            raise MomoError("result-conflict", "pending attempt changed", attempt=attempt)
        # Re-reading the workspace would turn a genuine replay into a different submission.
        submitted, _ = secrets.scan_value(reply)
        evidence = rewrites.live_json(pl.run.path, adir / "attempt.json") or {}
        if submitted == evidence.get("submitted") == rewrites.live_json(pl.run.path, adir / "result.json"):
            return _send(pl, pending, owner=owner)
        # Older pending results included the original name in their digest.
        artifacts = (pending.get("result") or {}).get("artifacts") or {}
        legacy = any(Path(name).is_absolute() or ".." in Path(name).parts for name in artifacts)
        oc = _outcome(pl, packet, reply, legacy_artifacts=legacy)
        if pending["result_sha256"] != oc.digest:
            raise MomoError(
                "pim-result-conflict", f"different reply for journaled attempt {attempt}", attempt=attempt
            )
        return _send(pl, pending, owner=owner)
    if ids[-1] != attempt:
        raise MomoError(
            "stale-attempt",
            f"attempt {attempt} of {occ['element']} was superseded by {ids[-1]}",
            attempt=attempt,
        )
    _current_worker(pl, attempt, packet)
    _recheck(pl.run)
    oc = _outcome(pl, packet, reply, formatting=True)
    _current_worker(pl, attempt, packet)
    _recheck(pl.run)
    if _bound_packet(pl.run, attempt) != packet:
        raise MomoError("result-conflict", "packet changed during formatting", attempt=attempt)
    T.persist_agent(adir, oc)
    return submit(pl, pr, packet["occurrence"], attempt, oc, d.claimant, owner, packet["element"])


def _require_attempt(attempt: Any) -> str:
    """An attempt id where one is required: refused (``attempt-missing``) before anything is
    read, written or acknowledged; a path-like value is never an attempt (``unknown-attempt``)."""
    if not isinstance(attempt, str) or not attempt.strip():
        raise MomoError("attempt-missing", f"an attempt id is required, got {attempt!r}")
    if "/" in attempt or attempt.startswith("."):
        raise MomoError("unknown-attempt", f"not an attempt id: {attempt!r}", attempt=attempt)
    return attempt


def _pending(packet: dict, attempt: str, oc: T.Outcome, claimant: str) -> dict:
    return {
        "schema": PENDING_SCHEMA,
        "attempt": attempt,
        "pid": packet["pid"],
        "namespace": packet["namespace"],
        "process_run": packet["process_run"],
        "occurrence": packet["occurrence"],
        "element": packet["element"],
        "kind": oc.kind,
        "outputs": oc.outputs,
        "result": oc.result,
        "reason": oc.reason,
        "result_sha256": oc.digest,
        "claimant": claimant,
    }


def submit(
    pl: P.Planner,
    pr: T.ProcRun,
    occurrence: str,
    attempt: str,
    oc: T.Outcome,
    claimant: str,
    owner: str | None,
    element: str,
    *,
    workspace=None,
) -> dict:
    """Persist the attempt id and result digest, then submit to pim, then record the ack."""
    adir = pl.run.path / "attempts" / attempt
    pending = rewrites.live_json(pl.run.path, adir / "pending.json")
    if pending is None:
        pending = _pending(
            {
                "pid": pr.pid,
                "namespace": pr.namespace,
                "process_run": pr.run,
                "occurrence": occurrence,
                "element": element,
            },
            attempt,
            oc,
            claimant,
        )
        pending["control_generation"] = pl.control_generation
        pending["persisted_at"] = _now()
        # the order in which results were accepted in this run (publish needs "the last attempt
        # that declared a path"; timestamps have one-second resolution and ids are hashes)
        pending["accepted_seq"] = sum(1 for _ in (pl.run.path / "attempts").glob("*/pending.json")) + 1
        doc = _controller_doc(pl.run)
        pin = doc.get("worker_starts", {}).get(attempt, {})
        if independent(pin):
            _recheck(pl.run)
            pending["native_writer"] = pin["writer_id"]
            T._write_json(
                adir / "native-submission.json", {"sha256": hashlib.sha256(T.canonical(pending)).hexdigest()}
            )
        with _controller_lock(pl.run):
            _recheck(pl.run)
            if (
                attempt in doc.get("issued_packets", {})
                or (doc.get("dispatch_claim") or {}).get("attempt") == attempt
            ):
                # A worker can write in the attempt directory. Retain the dispatcher's
                # first validated submission independently of its replay files.
                doc = _controller_doc(pl.run)
                digest = hashlib.sha256(T.canonical(pending)).hexdigest()
                expected = doc.setdefault("accepted_submissions", {}).setdefault(attempt, digest)
                if digest != expected:
                    raise MomoError("result-conflict", "submission was replaced", attempt=attempt)
                _write_controller_doc(pl.run, doc)
            T._write_json(adir / "pending.json", pending)
    _crash("before-submit", element, owner)
    return _send(pl, pending, owner=owner, workspace=workspace)


def _check_launch(pl, attempt, packet):
    directory = _safe_attempt(pl.run, attempt)
    if _bound_packet(pl.run, attempt) != packet:
        raise MomoError("result-conflict", "dispatch packet changed", attempt=attempt)
    if any(
        os.path.lexists(directory / name) for name in ("pending.json", "ack.json", "native-submission.json")
    ):
        raise MomoError("result-conflict", "submission predates worker launch", attempt=attempt)
    _current_worker(pl, attempt, packet)


def verify_submission(pl, pending, *, stopped=False):
    attempt = _require_attempt(pending["attempt"])
    adir = pl.run.path / "attempts" / attempt
    doc = _controller_doc(pl.run, allow_stopped=stopped)
    pin = doc.get("worker_starts", {}).get(attempt, {})
    claim = doc.get("dispatch_claim") or {}
    if (
        attempt in doc.get("issued_packets", {})
        or attempt in doc.get("accepted_submissions", {})
        or claim.get("attempt") == attempt
    ):
        expected = doc.get("accepted_submissions", {}).get(attempt)
        if expected != hashlib.sha256(T.canonical(pending)).hexdigest():
            raise MomoError("result-conflict", "unverified pending submission", attempt=attempt)
    if attempt in doc.get("issued_packets", {}):
        _bound_packet(pl.run, attempt, doc=doc)
        if doc.get("mode") in ("agent", "native") and not independent(pin):
            raise MomoError("controller-busy", "submission lacks worker launch proof", attempt=attempt)
    if (
        not independent(pin)
        and not pending.get("native_writer")
        and not (adir / "native-worker").exists()
        and not (adir / "agent-worker").exists()
        and not (adir / "native-submission.json").exists()
    ):
        return
    # Use the same read-only controller snapshot for the timing and submission checks.
    timing = Deadline(pl.run, attempt, adir, contextlib.nullcontext, lambda _: doc, _write_controller_doc)
    if not timing.data:
        raise MomoError("controller-busy", "missing dispatch timing", attempt=attempt)
    if (
        independent(pin)
        and not timing.data.get("released")
        and not (
            timing.data.get("retry_released")
            and timing.data.get("expiry") == "worker-timeout"
            and timing.data.get("writer_stopped_at")
            and pending.get("kind") == "fail"
        )
    ):
        raise MomoError("controller-busy", "writer release unconfirmed", attempt=attempt)
    if timing.data.get("expiry") and pending.get("kind") != "fail":
        raise MomoError("result-conflict", "expired worker cannot complete", attempt=attempt)
    proof = _read(adir / "native-submission.json") or {}
    if (
        not independent(pin)
        or pending.get("native_writer") != pin["writer_id"]
        or proof.get("sha256") != hashlib.sha256(T.canonical(pending)).hexdigest()
    ):
        raise MomoError("result-conflict", f"inspect attempt {attempt}: submission changed", attempt=attempt)
    oc = T.Outcome(pending["kind"], pending["outputs"], pending["result"], pending["reason"])
    if oc.digest != pending["result_sha256"]:
        raise MomoError("result-conflict", f"inspect attempt {attempt}: digest changed", attempt=attempt)


def _send(
    pl: P.Planner, pending: dict, *, workspace=None, owner: str | None = None, persist_ack: bool = True
) -> dict:
    if persist_ack:
        verify_submission(pl, pending)
    current = R.verify_pending(pl, pending, workspace) if R.protected_pending(pl, pending) else None
    if current:
        from . import okf_finish as F

        d, step, oc = current
        with F.locked(d, step, pending["attempt"]) as job:
            proc = d.require_current(step.pr, step.occurrence, pending["attempt"])
            if proc["status"] == "succeeded":
                R.check(R.verify_pending(pl, pending, workspace) is None)
                return _send_verified(pl, pending, owner=owner, persist_ack=persist_ack)
            R.check(proc["status"] == "running")
            R.check(
                job.finish(oc.evidence["tool"]["sync"], verify_only=True)
                == (oc.outputs, oc.result["artifacts"])
            )
            return _send_verified(pl, pending, owner=owner, persist_ack=persist_ack)
    return _send_verified(pl, pending, owner=owner, persist_ack=persist_ack)


def _check_tool_acceptance(pl, pending, packet):
    attempt = pending["attempt"]
    if (
        pending.get("claimant") != P.MOMOTRON
        or pending["namespace"] != pl._ns(pending["pid"])
        or any(
            pending.get(key) != packet.get(key) for key in ("attempt", "process_run", "occurrence", "element")
        )
    ):
        raise MomoError("result-conflict", "tool claim changed", attempt=attempt)
    pr = T.ProcRun(pending["pid"], pending["process_run"], pending["namespace"])
    PB.discard_read_view()
    row = pl._disp(P.MOMOTRON).require_current(pr, pending["occurrence"], attempt)
    current = row["attempts"][-1]
    if row["element"] != pending["element"] or current.get("actor") != P.MOMOTRON:
        raise MomoError("result-conflict", "tool identity changed", attempt=attempt)
    if current.get("status") == "running" and row["status"] != "running":
        raise MomoError("result-conflict", "tool occurrence stopped", attempt=attempt)
    if current.get("status") != "running" and _accepted_digest(pl, current) != pending["result_sha256"]:
        raise MomoError("pim-result-conflict", "accepted tool digest differs", attempt=attempt)


def _check_worker_acceptance(pl, pending):
    """Only a first worker completion consumes the current workspace bytes."""
    attempt = _require_attempt(pending["attempt"])
    directory = pl.run.path / "attempts" / attempt
    _safe_attempt(pl.run, attempt)
    packet = rewrites.live_packet(pl.run, directory / "packet.json")
    doc = _controller_doc(pl.run)
    if attempt in doc.get("issued_packets", {}) or pending.get("claimant") in (WORKER, "hook-agent"):
        packet = _bound_packet(pl.run, attempt, doc=doc)
    if not packet or packet.get("kind") != "agent":
        if pending.get("native_writer") or pending.get("claimant") in (WORKER, "hook-agent"):
            raise MomoError("result-conflict", "worker packet unavailable", attempt=attempt)
        if packet and packet.get("kind") == "tool":
            _check_tool_acceptance(pl, pending, packet)
        elif doc.get("mode"):
            raise MomoError("result-conflict", "attempt lacks its original packet", attempt=attempt)
        return
    actor = packet.get("actor") or WORKER
    if (
        packet.get("attempt") != attempt
        or pending.get("claimant") != actor
        or any(
            packet.get(key) != pending[key]
            for key in ("pid", "namespace", "process_run", "occurrence", "element")
        )
    ):
        raise MomoError("result-conflict", "worker journal identity changed", attempt=attempt)
    pr = T.ProcRun(packet["pid"], packet["process_run"], packet["namespace"])
    PB.discard_read_view()
    dispatcher = pl._disp(actor)
    row = dispatcher.occurrence(pr, packet["occurrence"])
    current = next((a for a in row.get("attempts", []) if a.get("attempt") == attempt), {})
    if current.get("status") not in ("succeeded", "failed"):
        row = dispatcher.require_current(pr, packet["occurrence"], attempt)
        current = row["attempts"][-1]
    if (
        current.get("actor") != actor
        or row.get("element") != packet["element"]
        or packet["namespace"] != pl._ns(packet["pid"])
    ):
        raise MomoError("result-conflict", "worker claim changed", attempt=attempt)
    outcome = T.Outcome(pending["kind"], pending["outputs"], pending["result"], pending["reason"])
    if current.get("status") in ("succeeded", "failed"):
        if _accepted_digest(pl, current) != outcome.digest:
            raise MomoError("pim-result-conflict", "accepted worker digest differs", attempt=attempt)
        # For a manual journal with a bad supplied digest but identical accepted
        # content, preserve PIM's digest-mismatch refusal. Supervised journals have
        # already passed verify_submission, which checks both digests.
        return
    if current.get("status") != "running" or row.get("status") != "running":
        raise MomoError("pim-result-conflict", "worker attempt is not running", attempt=attempt)
    # A journal records intent. Only the PIM read above establishes acceptance.
    if outcome.digest != pending["result_sha256"]:
        raise MomoError("result-conflict", "pending digest changed", attempt=attempt)
    if pending["kind"] == "complete":
        _check_formatted_artifacts(packet, outcome, attempt)


def _check_formatted_artifacts(packet, outcome, attempt):
    """Verify the complete declaration against the post-format digest map, without writing."""
    try:
        names = (outcome.outputs or {}).get("artifacts", [])
        digests = (outcome.result or {}).get("artifacts", {})
        if (
            not isinstance(names, list)
            or not all(isinstance(name, str) for name in names)
            or not isinstance(digests, dict)
            or set(names) != set(digests)
        ):
            raise ValueError
        if not names:
            return
        root = Path(packet["workspace"])
        if not root.is_absolute() or root.resolve(strict=True) != root or not root.is_dir():
            raise ValueError
        for name, digest in digests.items():
            path = (root / name).resolve(strict=True)
            if not path.is_relative_to(root) or not path.is_file() or T.sha256_file(path) != digest:
                raise ValueError
    except (AttributeError, KeyError, ValueError, TypeError, OSError, RuntimeError) as exc:
        raise MomoError(
            "result-conflict",
            f"inspect attempt {attempt}: formatted artifacts changed or unsafe",
            attempt=attempt,
            evidence="formatted-artifact-mismatch",
        ) from exc


@contextlib.contextmanager
def _submission_guard(pl, pending):
    from .observer_control import check_generation

    with _controller_lock(pl.run):
        check_generation(pl.run, pl.control_generation)
        from .supervision import require_effect

        require_effect(pl.run, pending["attempt"])
        expected = pending.get("control_generation", 1 if pl.run.meta.get("control_version") else 0)
        check_generation(pl.run, expected)
        _recheck(pl.run)
        yield


def _send_verified(pl, pending, *, owner, persist_ack):
    h = pl._h(pending["namespace"])
    if pending["attempt"] in _controller_doc(pl.run).get("issued_packets", {}):
        _check_worker_acceptance(pl, pending)
    elif pending.get("element") == Q.COMPARE or (
        pending.get("claimant") == WORKER and Q.is_attempt(pl, pending["attempt"])
    ):
        Q.verify_pending(pl, pending)
    else:
        _check_worker_acceptance(pl, pending)
    with _submission_guard(pl, pending):
        if pending["kind"] == "complete":
            ack = pl._call(
                "run-complete",
                h.run_complete,
                pending["occurrence"],
                attempt=pending["attempt"],
                outputs=pending["outputs"] or {},
                result=pending["result"],
                result_sha256=pending["result_sha256"],
                by=pending["claimant"],
            )
        else:
            ack = pl._call(
                "run-fail",
                h.run_fail,
                pending["occurrence"],
                attempt=pending["attempt"],
                reason=pending["reason"],
                result_sha256=pending["result_sha256"],
                by=pending["claimant"],
            )
    _crash("after-submit", pending["element"], owner)
    rec = {"ack": ack.get("ack"), "replayed": bool(ack.get("replayed")), "kind": pending["kind"]}
    adir = pl.run.path / "attempts" / pending["attempt"]
    if persist_ack:
        with _submission_guard(pl, pending):
            prior = _read(adir / "ack.json")
            if prior is None:
                T._write_json(adir / "ack.json", {**rec, "acked_at": _now()})
            elif rec["replayed"]:
                T._write_json(adir / "ack.json", {**prior, "replays": int(prior.get("replays", 0)) + 1})
    return {
        "attempt": pending["attempt"],
        **rec,
        "result_sha256": pending["result_sha256"],
        **(secrets.report(pl.run.path, pending["attempt"]) if persist_ack else {}),
    }


def _read(f: Path) -> dict | None:
    try:
        return json.loads(f.read_text(encoding="utf-8")) if f.is_file() else None
    except (OSError, ValueError) as exc:
        raise MomoError("prompt-record-error", "cannot read execution record") from exc


# ----------------------------------------------------------------------- controller


@contextlib.contextmanager
def _exclusive_lock(path: Path, *, blocking: bool = True):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX if blocking else fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    finally:
        os.close(fd)


@contextlib.contextmanager
def _recovery_lock(directory: Path):
    with contextlib.ExitStack() as stack:
        try:
            stack.enter_context(_exclusive_lock(directory, blocking=False))
        except BlockingIOError as exc:
            raise MomoError("controller-busy", f"inspect attempt {directory.name}: dispatch active") from exc
        yield


_held_controller = threading.local()


@contextlib.contextmanager
def _controller_lock(run: G.Run):
    # Nested effects on this thread share exclusion, but still revalidate their lease.
    key = run.path.resolve()
    if getattr(_held_controller, "path", None) == key:
        yield
        return
    with _exclusive_lock(run.path):
        previous = getattr(_held_controller, "path", None)
        _held_controller.path = key
        try:
            yield
        finally:
            _held_controller.path = previous


def _recheck(run):
    ctl = getattr(_held_controller, "owner", None)
    if ctl is not None and ctl.run.path == run.path:
        ctl._require_lease(_controller_doc(run), time.time())


def _fenced(effect):
    @functools.wraps(effect)
    def checked(self, *args, **kwargs):
        with self._lease_guard():
            return effect(self, *args, **kwargs)

    return checked


class Controller:
    """The execution loop of one graph run (see the module docstring)."""

    def __init__(
        self,
        pl: P.Planner,
        workspace: Path,
        worker: Callable[[dict], Any] | None,
        *,
        owner: str | None = None,
        sessions: Sessions | None = None,
        ttl: float = 60.0,
        lease_pid: int | None = None,
    ):
        self.pl, self.run = pl, pl.run
        from .observer_control import capture_generation

        self.control_generation = getattr(pl, "control_generation", None)
        if self.control_generation is None:
            self.control_generation = capture_generation(self.run, read_only=True)
        self.pol = Y.Policy(pl)
        self.raw_workspace = getattr(pl, "sync_workspace", workspace)
        if "okf-sync" in getattr(pl, "manifest", {}).get("processes", {}):
            self.workspace = T.okf_sync.workspace_path(self.raw_workspace)
        else:
            self.workspace = Path(workspace).resolve()
        self.worker = worker
        self.owner = owner or f"controller-{uuid.uuid4().hex[:8]}"
        self.sessions = sessions
        self.ttl = ttl
        self.token: int | None = None
        self.lease_pid = lease_pid or os.getpid()
        self.request: tuple[Any, bytes | None] | None = None
        self.publishing = False
        self.native_id = None
        if isinstance(pl, P.Planner):
            pl.check_effect = _recheck
        self.paused: dict[str, str] = {}
        self.log: list[dict] = []

    # -- lease and heartbeat (supervisor-style fencing) ----------------------------------

    @property
    def file(self) -> Path:
        return self.run.path / CONTROLLER_FILE

    def acquire(self) -> dict:
        """Take the run's controller lease: free, expired, held by a dead process, or ours. Each
        new holder gets a higher fencing token; a fenced controller stops mutating."""
        from .observer_control import check_generation

        with _controller_lock(self.run):
            check_generation(self.run, self.control_generation)
            cur = _controller_doc(self.run)
            if self.native_id is None:
                reject_native(cur)
                if self.request is not None:
                    _authorize_turn(self, cur, *self.request)
                elif _active_prompt(cur):
                    raise MomoError("controller-busy", "agent prompt owns this run")
                if self.token is None:
                    if (
                        self.request is None
                        and not self.publishing
                        and (cur.get("mode") or _prompt_history(self.run))
                    ):
                        raise MomoError("controller-busy", "reserved launch required")
                    guard_dispatch(self.run, cur)
            elif self.token is None and (
                cur["native"]["phase"] != "starting"
                or cur["native"]["deadline"] <= time.time()
                or cur["native"]["pid"] != os.getpid()
            ):
                raise MomoError("controller-fenced", "invalid startup reservation")
            elif cur.get("native", {}).get("launch_id") != self.native_id:
                raise MomoError("controller-fenced", "reservation replaced")
            lease: dict = cur.get("lease") or {}
            now = time.time()
            if self.token is not None:
                self._require_lease(cur, now)
            if (
                lease
                and lease["expires"] > now
                and (lease.get("host") != platform.node() or _alive(lease.get("pid")))
            ):
                if not (
                    lease["owner"] == self.owner
                    and lease.get("pid") == self.lease_pid
                    and lease.get("host") == platform.node()
                    and lease.get("token") == cur.get("token")
                ):
                    raise MomoError(
                        "controller-busy",
                        f"run {self.run.run_id} is controlled by {lease['owner']}",
                        owner=lease["owner"],
                    )
                # A fresh verb of the same live prompt can reuse its fencing token.
                lease["expires"] = now + self.ttl
            else:
                token = int(cur.get("token", 0)) + 1
                cur.update(
                    token=token,
                    lease={
                        "control_generation": self.control_generation,
                        "owner": self.owner,
                        "token": token,
                        "pid": self.lease_pid,
                        "tick": process_identity(self.lease_pid),
                        "host": platform.node(),
                        "acquired": now,
                        "expires": now + self.ttl,
                    },
                    sessions={r: self.sessions.name(r) for r in ROLES}
                    if self.sessions
                    else cur.get("sessions"),
                    restarts=int(cur.get("restarts", 0)) + (1 if lease else 0),
                )
            if self.request and cur.get("turn"):
                cur["turn"]["fence"] = cur["token"]
                cur.update(phase="executing", current=None)
            _write_controller_doc(self.run, cur)
            self.token = int(cur["token"])
            return cur

    def _owns_lease(self, cur: dict) -> bool:
        lease = cur.get("lease") or {}
        return (
            self.token is not None
            and (self.native_id is None or cur.get("native", {}).get("launch_id") == self.native_id)
            and lease.get("control_generation", self.control_generation) == self.control_generation
            and cur.get("token") == lease.get("token") == self.token
            and lease.get("owner") == self.owner
            and lease.get("pid") == self.lease_pid
            and (lease.get("tick") is None or process_identity(self.lease_pid) == lease["tick"])
            and lease.get("host") == platform.node()
        )

    def _require_lease(self, cur: dict, now: float) -> dict:
        from .observer_control import check_generation

        check_generation(self.run, self.control_generation)
        if self.native_id:
            authority = self.run.path / "supervision.json"
            if authority.exists():
                state = _read(authority)
                if not state:
                    raise MomoError("controller-fenced", "Missing supervision state")
                if state.get("desired") != "removed":
                    reservation = state.get("reservation") or {}
                    approved = reservation.get("launch_id") or state.get("launch_id")
                    if (
                        state.get("desired") not in ("running", "suspended", "draining")
                        or approved != self.native_id
                    ):
                        raise MomoError("controller-fenced", "Native launch lacks supervision authority")
            native = cur.get("native") or {}
            if (
                native.get("phase") not in ("starting", "running")
                or native.get("pid") != os.getpid()
                or native.get("owner") != self.owner
                or native.get("host") != platform.node()
                or native.get("boot") != boot()
                or native.get("tick") != process_identity(self.lease_pid)
                or native.get("run_id") != self.run.run_id
                or native.get("store_uuid") != self.run.meta["store"]["store_uuid"]
                or (native.get("phase") == "starting" and native.get("deadline", 0) <= now)
                or native.get("token", self.token) != self.token
            ):
                raise MomoError("controller-fenced", "native launch expired or replaced")
        if self.request and self.request[1] is not None:
            _check_turn(self, cur, self.request[1])
        elif self.native_id is None and (_active_prompt(cur) or (cur.get("mode") and not self.publishing)):
            raise MomoError("controller-fenced", "controller reservation changed")
        if not self._owns_lease(cur) or cur["lease"]["expires"] <= now or not _alive(self.lease_pid):
            raise MomoError("controller-fenced", f"lease token {self.token} is no longer current")
        return cur["lease"]

    def pin_claim(self, attempt, owner, *, tool=False):
        """Retain supervised identity across the gap before packet and worker creation."""
        with _controller_lock(self.run):
            from .supervision import require_effect

            require_effect(self.run, attempt)
            doc = _controller_doc(self.run)
            if doc.get("mode") not in ("agent", "native"):
                return
            self._require_lease(doc, time.time())
            launch = (doc.get("native") or {}).get("launch_id") or (doc.get("prompt") or {}).get("prompt_id")
            doc.update(
                dispatch_attempt=attempt,
                dispatch_claim=dict(
                    attempt=attempt,
                    owner=owner,
                    launch=launch,
                    token=self.token,
                    tool=tool,
                    control_generation=self.control_generation,
                ),
            )
            _write_controller_doc(self.run, doc)

    def pin_packet(self, attempt, packet):
        with self._lease_guard():
            doc = _controller_doc(self.run)
            identity = _packet_identity(packet)
            if doc.setdefault("issued_packets", {}).setdefault(attempt, identity) != identity:
                raise MomoError("result-conflict", "attempt already has a different packet", attempt=attempt)
            _write_controller_doc(self.run, doc)

    def beat(self, phase: str | None = None, **info: Any) -> None:
        with _controller_lock(self.run):
            cur = _controller_doc(self.run)
            now = time.time()
            self._require_lease(cur, now)["expires"] = now + self.ttl
            cur.update(heartbeat=now, heartbeat_at=_now())
            if phase is not None:
                if info:
                    info["control_generation"] = self.control_generation
                cur.update(phase=phase, current=info or None)
            _write_controller_doc(self.run, cur)

    @contextlib.contextmanager
    def _keepalive(self):
        """Renew during blocking work. The caller must still fence its result commit."""
        if getattr(_held_controller, "path", None) == self.run.path.resolve():
            yield
            return
        stopped = threading.Event()

        def renew() -> None:
            while not stopped.wait(self.ttl / 3):
                try:
                    self.beat()
                except MomoError:
                    return  # an expired or replaced token cannot be revived

        heartbeat = threading.Thread(target=renew, daemon=True)
        heartbeat.start()
        try:
            yield
        finally:
            stopped.set()
            heartbeat.join()

    @contextlib.contextmanager
    def _lease_guard(self):
        """Validate the token and exclude takeover until the mutation completes."""
        with _controller_lock(self.run):
            self._require_lease(_controller_doc(self.run), time.time())
            previous = getattr(_held_controller, "owner", None)
            _held_controller.owner = self
            try:
                yield
            finally:
                _held_controller.owner = previous

    def finish_step(self, phase):
        if self.native_id is None:
            self.release(phase)

    def release(self, phase: str) -> None:
        with _controller_lock(self.run):
            cur = _controller_doc(self.run)
            now = time.time()
            if self._owns_lease(cur) and cur["lease"]["expires"] > now and _alive(self.lease_pid):
                try:
                    self._require_lease(cur, now)
                except MomoError:
                    return
                cur.update(lease=None, phase=phase, heartbeat=now, heartbeat_at=_now())
                _write_controller_doc(self.run, cur)
                self.token = None

    # -- preparation ---------------------------------------------------------------------

    @_fenced
    def prepare(self) -> dict | None:
        """Mount the validated revision, resolve and seal the policy (automatic, no approvals);
        returns an envelope when execution cannot start."""
        rev = self.pl.latest()
        if self.pl.validated_subject() != rev["digest"]:
            raise MomoError("plan-not-validated", f"plan revision {rev['n']} has not passed validation")
        _recheck(self.run)
        self.pol.mount_revision()
        res = self.pol.resolutions()
        if not res or res[-1]["revision"] != rev["digest"]:
            _recheck(self.run)
            out = self.pol.resolve()
            if out["result"] == "blocked-human":
                return {
                    "result": "blocked-human",
                    "interventions": out["interventions"],
                    "reason": "policy-conflict",
                }
        r = self.pol.resolutions()[-1]
        if r.get("sealed") is None:
            try:
                _recheck(self.run)
                self.pol.seal()
            except MomoError as e:
                if e.code == "policy-conflict":
                    return {"result": "blocked-human", "reason": e.code, "interventions": self._open()}
                raise
        return None

    def _active_gates(self, *, require_seal: bool = False) -> list[dict]:
        mount = self.pol.exec_mount()
        for r in reversed(self.pol.resolutions()):
            if r["revision"] == mount["digest"] and r.get("sealed") is not None:
                return r.get("gates") or []
        if require_seal:
            raise MomoError("policy-unsealed", "prepare the executing mount before dispatch or close")
        return []

    @staticmethod
    def _gate_key(gate: dict, generation: int, mount: str) -> str:
        return f"gate:{gate['gate']}:{gate['at']}:{gate['owner']}:{generation}:{mount}"

    def _decision_state(self, st: dict) -> tuple[list[dict], list[dict]]:
        """Current open requests and recorded gate refusals for this execution mount."""
        mount = self.pol.exec_mount()["name"]
        active = {
            P._sha(self._gate_key(g, st[g["owner"]]["generation"], mount))[:16]: g
            for g in self._active_gates()
            if g["owner"] in st and not st[g["owner"]]["closed"]
        }
        open_requests, refusals = [], []
        for iv in self.pl.interventions():
            if iv["hook"] in R.HOOKS:
                if R.live(self.pl, iv):
                    if iv["status"] == "open":
                        open_requests.append(iv)
                    elif iv.get("action") not in ("continue", "approve", "reconcile"):
                        refusals.append(iv)
                continue
            gate = active.get(iv["request_id"])
            if iv["status"] == "open":
                if iv["hook"] != GATE_HOOK or gate is not None:
                    open_requests.append(iv)
            elif gate is not None and iv.get("action") != self._approval(gate):
                refusals.append(iv)
        return open_requests, refusals

    @staticmethod
    def _approval(gate: dict) -> str:
        # Existing named policy choices use the first choice unless approval is explicit.
        return "approve" if "approve" in gate["options"] else gate["options"][0]

    def _open(self) -> list[dict]:
        return [
            iv
            for iv in self.pl.interventions()
            if iv["status"] == "open" and (iv["hook"] not in R.HOOKS or R.live(self.pl, iv))
        ]

    # -- graph state ---------------------------------------------------------------------

    @PB.read_scope()
    def state(self) -> dict[str, dict]:
        """Every owner of the executing mount: id, kind, closed, children (aliases), ready."""
        ids = self.pol._owner_ids()
        by_id = {v: k for k, v in ids.items()}
        h = self.pl._h(self.pol.plan_ns)
        ready = {
            r["id"] for r in self.pl._call("readiness", h.builtin, "readiness", {})["ready"] if r.get("ready")
        }
        out = {}
        for alias, oid in ids.items():
            gs = self.pl._call("guard-show", h.guard_show, oid)
            node = self.pl._call("node-show", h.node_show, {"id": oid})["node"]
            out[alias] = {
                "id": oid,
                "kind": node["kind"],
                "props": node.get("props") or {},
                "closed": node.get("effective_status") == "closed",
                "children": [by_id.get(c["id"], c["id"]) for c in gs.get("children") or []],
                "open_children": [
                    by_id.get(c["id"], c["id"]) for c in gs.get("children") or [] if not c.get("closed")
                ],
                "ready": oid in ready,
                "generation": int(gs.get("generation") or 1),
                "parents": [],
            }
        for alias, owner in out.items():
            for child in owner["children"]:
                if child in out:
                    out[child]["parents"].append(alias)
        return out

    # -- the loop --------------------------------------------------------------------------

    def recover_native(self, sessions):
        """Inspect all interrupted writers before allowing new work on this store."""
        doc = _controller_doc(self.run)
        attempts = self.run.path / "attempts"
        starts = doc.get("worker_starts", {})
        known = {a for a, pin in starts.items() if pin.get("native_launch")}
        known.update(path.parent.name for path in attempts.glob("*/native-worker"))
        saved = []
        for marker in attempts.glob("*/native-effect"):
            if not marker.with_name("pending.json").is_file():
                raise MomoError(
                    "controller-busy",
                    f"inspect attempt {marker.parent.name}: tool outcome unknown",
                    attempt=marker.parent.name,
                )
        for attempt in sorted(known):
            directory = attempts / _require_attempt(attempt)
            if (directory / "ack.json").is_file():
                with _exclusive_lock(directory, blocking=False), self._lease_guard():
                    pending = rewrites.live_json(self.run.path, directory / "pending.json")
                    if not pending or pending.get("attempt") != attempt:
                        raise MomoError(
                            "result-conflict", "ack lacks matching native submission", attempt=attempt
                        )
                    ack = rewrites.live_json(self.run.path, directory / "ack.json") or {}
                    proof = ack.get("ack") or {}
                    if (
                        proof.get("attempt") != attempt
                        or proof.get("result_sha256") != pending["result_sha256"]
                        or ack.get("kind") != pending["kind"]
                    ):
                        raise MomoError("result-conflict", "native acknowledgment changed", attempt=attempt)
                    verify_submission(self.pl, pending)
                    _check_worker_acceptance(self.pl, pending)
                    proc = T.ProcRun(pending["pid"], pending["process_run"], pending["namespace"])
                    row = self.pl._disp(pending["claimant"]).occurrence(proc, pending["occurrence"])
                    accepted = [item for item in row["attempts"] if item["attempt"] == attempt]
                    if (
                        len(accepted) != 1
                        or _accepted_digest(self.pl, accepted[0]) != pending["result_sha256"]
                    ):
                        raise MomoError(
                            "pim-result-conflict", "ack has no matching PIM acceptance", attempt=attempt
                        )
                continue
            try:
                with _exclusive_lock(directory, blocking=False):
                    timing = Deadline(
                        self.run,
                        attempt,
                        directory,
                        self._lease_guard,
                        _controller_doc,
                        _write_controller_doc,
                    )
                    if not timing.data or not timing.data.get("native_launch"):
                        raise MomoError("controller-busy", "native launch proof missing")
                    pending = rewrites.live_json(self.run.path, directory / "pending.json")
                    packet = _bound_packet(self.run, attempt)
                    if packet is None:
                        raise MomoError("result-conflict", "missing recovery packet")
                    if pending is not None:
                        if pending.get("attempt") != attempt:
                            raise MomoError("result-conflict", "pending identity changed")
                        verify_submission(self.pl, pending)
                    else:
                        pr = T.ProcRun(packet["pid"], packet["process_run"], packet["namespace"])
                        disp = self.pl._disp(packet.get("actor") or WORKER)
                        disp.require_current(pr, packet["occurrence"], attempt)
                        saved.append(attempt)
            except (MomoError, OSError, ValueError, KeyError) as exc:
                raise MomoError(
                    "controller-busy", f"inspect attempt {attempt}: {exc}", attempt=attempt
                ) from exc
        self.settle()
        for attempt in saved:
            self.worker = AcpxWorker(sessions)
            try:
                self.dispatch(attempt, self.native_id)
            finally:
                self.worker = None

    @PB.read_scope()
    def settle(self) -> list[dict]:
        """Replay pending submissions and record refusals that PIM identifies by contract code."""
        out = []
        for pf in sorted((self.run.path / "attempts").glob("*/pending.json")):
            with contextlib.ExitStack() as fence:
                if not (pf.parent / "ack.json").exists():
                    fence.enter_context(_recovery_lock(pf.parent))
                fence.enter_context(self._lease_guard())
                ack = pf.parent / "ack.json"
                if ack.is_file() and Q.PID not in getattr(self.pl, "manifest", {}).get("processes", {}):
                    continue
                pending = rewrites.live_json(self.run.path, pf)
                if ack.is_file():
                    if pending and pending.get("element") == "okf-sync#sync/finish":
                        R.check(pending.get("attempt") == pf.parent.name)
                        if pending.get("kind") == "complete":
                            proc = T.ProcRun(Q.PID, pending["process_run"], self.pl._ns(Q.PID))
                            row = self.pl._disp(P.MOMOTRON).require_current(
                                proc, pending["occurrence"], pending["attempt"]
                            )
                            if row["status"] == "succeeded":
                                R.verify_pending(self.pl, pending, self.raw_workspace)
                                continue
                            R.check(row["status"] == "running")
                        else:
                            continue
                    else:
                        continue
                if pending is not None:
                    R.check(pending["attempt"] == pf.parent.name)
                    out.append(self._settle_pending(pending, ack))
        return out

    def _settle_pending(self, pending: dict, ack: Path) -> dict:
        from .supervision import require_effect

        require_effect(self.run, pending["attempt"])
        terminal = {"stale_attempt", "unknown_attempt", "result_conflict", "not_running"}
        verify_submission(self.pl, pending)
        rejected_payload = {"result_digest_mismatch", "output_contract_violation"}
        recovery = ack.with_name("refusal.json")
        refusal = rewrites.live_json(self.run.path, recovery)
        if refusal is not None:
            expected = _controller_doc(self.run).get("refusals", {}).get(pending["attempt"])
            if expected != hashlib.sha256(T.canonical(refusal)).hexdigest():
                raise MomoError("result-conflict", "unverified refusal marker", attempt=pending["attempt"])
        if refusal is None:
            try:
                return _send(self.pl, pending, workspace=self.raw_workspace)
            except MomoError as e:
                answer = e.detail.get("pim") or {}
                code = answer.get("contract_code")
                if code not in terminal | rejected_payload:
                    raise
                refusal = {"refused": e.code, "contract_code": code, "message": answer["message"]}
                if code in rejected_payload:
                    # Keep the original refusal across a crash before or after submitting the failure.
                    _recheck(self.run)
                    doc = _controller_doc(self.run)
                    doc.setdefault("refusals", {})[pending["attempt"]] = hashlib.sha256(
                        T.canonical(refusal)
                    ).hexdigest()
                    _write_controller_doc(self.run, doc)
                    _recheck(self.run)
                    T._write_json(recovery, refusal)
        if refusal["contract_code"] in rejected_payload:
            reason = f"{refusal['contract_code']}: {refusal['message']}"
            failed = {
                **pending,
                "kind": "fail",
                "reason": reason,
                "result_sha256": self.pl.pim.result_digest("fail", reason=reason),
            }
            try:
                _send(self.pl, failed, persist_ack=False)
            except MomoError as e:
                answer = e.detail.get("pim") or {}
                if not answer.get("contract_code"):
                    raise
                refusal["failure_refused"] = {"code": answer["contract_code"], "message": answer["message"]}
        _recheck(self.run)
        T._write_json(ack, refusal)
        return {"attempt": pending["attempt"], "refused": refusal["refused"]}

    @PB.read_scope()
    def run_loop(self, max_steps: int = 500) -> dict:
        self.acquire()
        try:
            from .observer_delivery import verification_gate

            if parked := verification_gate(self.pl, _controller_doc(self.run)):
                self.release(parked["result"])
                return parked
            if self.sessions:
                for role in ROLES:
                    if role == WORKER and Q.PID in getattr(self.pl, "manifest", {}).get("processes", {}):
                        continue  # A normal worker is started lazily by AcpxWorker.
                    self.sessions.ensure(role)
            self.beat("settling")
            settled = self.settle()
            from .observer_delivery import boundary

            boundary(self)
            blocked = self.prepare()
            if blocked:
                self.release("blocked")
                return {**blocked, "settled": settled, **secrets.report(self.run.path)}
            for _ in range(max_steps):
                try:
                    act = self.step()
                except Deferred as pause:
                    if pause.decision.get("action") != "okf-context":
                        raise
                    self.finish_step("in-progress")
                    return {"result": "in-progress", "foreground": pause.decision, "settled": settled}

                self.log.append(act)
                if act["kind"] != "progress":
                    break
            out = self.summary(settled)
            self.finish_step(out["result"])
            return out
        except BaseException:
            with contextlib.suppress(Exception):
                self.release("error")
            raise

    @PB.read_scope()
    def summary(self, settled: list | None = None) -> dict:
        st = self.state()
        done = all(o["closed"] for o in st.values())
        ivs, refusals = self._decision_state(st)
        result = (
            "completed" if done else ("blocked-human" if ivs or refusals or self.paused else "in-progress")
        )
        return {
            "result": result,
            **({"reason": "gate-rejected", "rejected_gates": refusals} if refusals else {}),
            "closed": sorted(a for a, o in st.items() if o["closed"]),
            "open": sorted(a for a, o in st.items() if not o["closed"]),
            "paused": dict(sorted(self.paused.items())),
            "interventions": ivs,
            "settled": settled or [],
            "steps": len(self.log),
            **secrets.report(self.run.path),
        }

    # -- verb entry points (the controller agent's bounded steps) -------------------------

    @PB.read_scope()
    def controller_step(self, max_steps: int = 500) -> dict:
        """One decision for the controller agent: settle, prepare, progress automatic steps
        (invocations, tool steps, gateways, hook evidence), then return the next decision
        (``work-ready`` with ``dispatch`` or ``close``) or the run's state (``completed``,
        ``blocked-human`` with the open requests, ``in-progress``)."""
        self.acquire()
        self.beat("step")
        from .observer_delivery import verification_gate

        if parked := verification_gate(self.pl, _controller_doc(self.run)):
            self.finish_step(parked["result"])
            return parked
        settled = self.settle()
        from .observer_delivery import boundary
        from .supervision import require_claim

        with _controller_lock(self.run):
            require_claim(self.run)
        boundary(self)
        blocked = self.prepare()
        if blocked:
            self.finish_step("blocked-human")
            return {**blocked, "settled": settled, **secrets.report(self.run.path)}
        for _ in range(max_steps):
            try:
                act = self.step()
            except Deferred as d:
                if d.decision.get("action") == "okf-context":
                    self.finish_step("in-progress")
                    return {"result": "in-progress", "foreground": d.decision, "settled": settled}
                self.beat("decided", **{k: v for k, v in d.decision.items() if k != "packet"})
                return {
                    "result": "work-ready",
                    "decision": d.decision,
                    "settled": settled,
                    **secrets.report(self.run.path),
                }
            self.log.append(act)
            if act["kind"] != "progress":
                break
        out = self.summary(settled)
        if out["result"] in ("completed", "blocked-human"):
            self.finish_step(out["result"])
        else:
            self.beat("idle")
        return out

    @PB.read_scope()
    def dispatch(self, attempt: str | None, launch_prompt_id=None) -> dict:
        """Prompt the worker with one attempt's packet and accept its reply (idempotent: an
        attempt already persisted is settled, a reply the worker already wrote is accepted
        without prompting again)."""
        attempt = _require_attempt(attempt)
        adir = self.run.path / "attempts" / attempt
        with _controller_lock(self.run):
            from .supervision import require_effect

            require_effect(self.run, attempt)
            # A rejected manual dispatch must not take the lease needed by a foreground reply.
            doc = _controller_doc(self.run)
            from .observer_delivery import verification_gate

            if parked := verification_gate(self.pl, doc):
                return parked
            if not doc.get("mode"):
                Q.reject_dispatch(_bound_packet(self.run, attempt, doc=doc))
            self.acquire()
            with self._lease_guard():
                packet = _bound_packet(self.run, attempt)
            Q.reject_dispatch(packet)
            if packet is None or packet.get("kind") != "agent":
                raise MomoError("unknown-attempt", f"no agent packet for attempt {attempt}", attempt=attempt)
        # Verbs from one prompt share a token. Exclude duplicate workers for this attempt,
        # including after a takeover, until a previous dispatch has stopped writing its files.
        with contextlib.ExitStack() as locks:
            try:
                locks.enter_context(_exclusive_lock(adir, blocking=False))
            except BlockingIOError as exc:
                raise MomoError("controller-busy", f"attempt {attempt} is being dispatched") from exc
            if isinstance(self.worker, AcpxWorker):
                with _controller_lock(self.run):
                    self.worker.timeout = _dispatch_timeout(self.run, launch_prompt_id, self.worker.timeout)
            from .observer_shutdown import dispatcher

            with dispatcher(self.run, attempt, self.control_generation):
                return self._dispatch_packet(attempt, adir, packet)

    def _dispatch_packet(self, attempt: str, adir: Path, packet: dict) -> dict:
        Q.reject_dispatch(packet)
        Q.check(not Q.is_attempt(self.pl, attempt))
        Q.check(packet.get("attempt", attempt) == attempt)
        self.beat("dispatch", attempt=attempt, owner=packet.get("owner"))
        with self._lease_guard():
            if _bound_packet(self.run, attempt) != packet:
                raise MomoError("result-conflict", "packet changed while waiting", attempt=attempt)
        pending = rewrites.live_json(self.run.path, adir / "pending.json")
        if pending is not None:
            if pending.get("attempt") != attempt:
                raise MomoError(
                    "result-conflict", f"inspect attempt {attempt}: pending identity changed", attempt=attempt
                )
            if (adir / "native-worker").exists() or (adir / "agent-worker").exists():
                timing = Deadline(
                    self.run, attempt, adir, self._lease_guard, _controller_doc, _write_controller_doc
                )
                if not timing.data or not independent(timing.data):
                    raise MomoError("controller-busy", "pending launch unconfirmed", attempt=attempt)
            with self._lease_guard():
                return {"result": "ok", "settled": True, **_send(self.pl, pending, owner=packet.get("owner"))}
        deadline = None
        if isinstance(self.worker, AcpxWorker):
            deadline = Deadline(
                self.run, attempt, adir, self._lease_guard, _controller_doc, _write_controller_doc
            )
            deadline.native = self.native_id is not None
            deadline.agent = self.native_id is None
            self.worker.deadline = deadline
            if deadline.data:
                self.worker.timeout = max(0, math.ceil(deadline.remaining()))
        reply = rewrites.live_json(self.run.path, adir / "result.json")
        if deadline and deadline.data and not independent(deadline.data):
            raise MomoError(
                "controller-busy",
                f"inspect attempt {attempt}: legacy launch lacks turn proof",
                attempt=attempt,
            )
        if deadline and reply is not None and not (deadline.data and deadline.data.get("released")):
            raise MomoError(
                "controller-busy", f"inspect attempt {attempt}: reply predates proof", attempt=attempt
            )
        if deadline and reply is not None:
            deadline.observe_result(adir / "result.json")
        if (
            deadline
            and deadline.data
            and (deadline.data.get("native_launch") or deadline.data.get("released"))
            and (reply is None or deadline.expired())
        ):
            raise MomoError(
                "controller-busy", f"inspect attempt {attempt}: reply missing or late", attempt=attempt
            )
        if deadline and deadline.expired():
            reply = deadline.failure()
        if reply is None:
            alias = packet.get("owner")
            if not isinstance(alias, str):
                raise MomoError("unknown-attempt", f"attempt {attempt} has no plan owner")
            st = self.state()
            self._require_ready(alias, st)
            reply = self._worker_reply(packet)
            if self.native_id:
                _crash("after-result", packet["element"], alias)
        with self._lease_guard():
            if packet.get("attempt") and _bound_packet(self.run, attempt) != packet:
                raise MomoError("result-conflict", "packet changed after wait", attempt=attempt)
            if deadline and deadline.data and deadline.data.get("released"):
                if reply != rewrites.live_json(self.run.path, adir / "result.json"):
                    raise MomoError(
                        "controller-busy", f"inspect attempt {attempt}: conflicting reply", attempt=attempt
                    )
                deadline.verify_native(deadline.data)
            if (
                deadline
                and deadline.data
                and not deadline.data.get("expiry")
                and (adir / "result.json").exists()
            ):
                deadline.observe_result(adir / "result.json")
                if deadline.expired():
                    deadline.data["expiry"] = "worker-timeout"
                    deadline.save()
                    reply = {"status": "failed", "summary": "worker-timeout"}
            ack = accept_reply(self.pl, attempt, reply, packet.get("owner"))
        self.beat("dispatched", attempt=attempt, owner=packet.get("owner"))
        expiry = deadline.data.get("expiry") if deadline and deadline.data else None
        return {"result": "ok", "owner": packet.get("owner"), **ack, **({"reason": expiry} if expiry else {})}

    def _worker_reply(self, packet: dict) -> Any:
        Q.reject_dispatch(packet)
        if "attempt" in packet:
            with self._lease_guard():
                from .supervision import require_effect

                require_effect(self.run, packet["attempt"])
                _check_launch(self.pl, packet["attempt"], packet)
        if self.worker is None:
            raise MomoError("usage", "dispatch needs a worker")
        self.beat()  # Refresh and fence immediately before handing off to the worker.
        PB.discard_read_view()
        with self._keepalive():
            from .worktree import verify

            if verify(self.run, self.workspace):
                if packet.get("workspace") != str(self.workspace):
                    raise MomoError("worktree-mismatch", "Check worker packet workspace")
            return self.worker(packet)

    def _deliver(self, attempt: str, packet: dict, owner: str | None) -> None:
        reply = self._worker_reply(packet)
        with self._lease_guard():
            accept_reply(self.pl, attempt, reply, owner)

    @PB.read_scope()
    def close_owner(self, alias: str) -> dict:
        """The guarded close requested by the controller agent: only an owner whose work and
        children are finished, every sealed hook succeeded and every close gate approved;
        pim's own guard has the last word (``close-guarded``)."""
        from .supervision import require_claim

        with _controller_lock(self.run):
            require_claim(self.run)
        self.acquire()
        st = self.state()
        if alias not in st:
            raise MomoError("owner-missing", f"no plan node {alias!r} in the executing mount")
        o = st[alias]
        if o["closed"]:
            return {"result": "ok", "owner": alias, "closed": True, "existing": True}
        self._require_ready(alias, st)
        if o["open_children"]:
            raise MomoError("owner-not-finished", f"{alias} has open children {o['open_children']}")
        if not o["children"] and "decision-gate" not in o["props"]:
            inv = self._latest_work(alias, o)
            if inv is None or not inv["run_state"].get("success"):
                raise MomoError("owner-not-finished", f"{alias}'s work has not succeeded")
        with self._lease_guard():
            require_claim(self.run)
            allowed = self._gate(alias, o, {"close"}, self._active_gates())
        if not allowed:
            raise MomoError("decision-pending", self.paused[alias], owner=alias)
        self.beat("close", owner=alias)
        with self._lease_guard():
            require_claim(self.run)
            self.pol.close(alias)
        return {"result": "ok", "owner": alias, "closed": True}

    def step(self) -> dict:
        """Progress one owner: leaves first (their work, hooks, close), then containers."""
        st = self.state()
        if all(o["closed"] for o in st.values()):
            return {"kind": "completed"}
        order = sorted(st, key=lambda a: (bool(st[a]["children"]), a))
        gates = self._active_gates()
        for alias in order:
            o = st[alias]
            if o["closed"] or not o["ready"] or alias in self.paused:
                continue
            if not self._start_allowed(alias, st, gates):
                continue
            if not o["children"] and "decision-gate" not in o["props"]:
                act = self._leaf(alias, o)
            elif not o["open_children"]:
                act = self._finish(alias, o)
            else:
                continue
            if act is not None:
                return act
        return {"kind": "idle"}

    def _start_allowed(self, alias: str, st: dict, gates: list[dict]) -> bool:
        """Check container start gates before their descendants' work can start."""
        seen = set()

        def allowed(owner: str) -> bool:
            if owner in seen or st[owner]["closed"]:
                return True
            seen.add(owner)
            for parent in st[owner]["parents"]:
                if not allowed(parent):
                    self.paused[owner] = self.paused[parent]
                    return False
            return self._gate(owner, st[owner], {"start", "plan"}, gates)

        return allowed(alias)

    def _require_ready(self, alias: str, st: dict) -> None:
        if alias not in st or not st[alias]["ready"] or st[alias]["closed"]:
            raise MomoError("owner-not-ready", f"{alias}: owner is not ready", owner=alias)
        if not self._start_allowed(alias, st, self._active_gates(require_seal=True)):
            raise MomoError("decision-pending", self.paused[alias], owner=alias)

    def _gate(self, alias: str, o: dict, points: set[str], gates: list[dict]) -> bool:
        """Persist the request before waiting and reuse its decision on resume."""
        for g in gates:
            if g["owner"] != alias or g["at"] not in points:
                continue
            at = g["at"]
            mount = self.pol.exec_mount()
            key = self._gate_key(g, o["generation"], mount["name"])
            iv = next((i for i in self.pl.interventions() if i["request_id"] == P._sha(key)[:16]), None)
            if iv is None:
                with self._lease_guard():
                    iv = self.pl.raise_request(
                        key,
                        hook=GATE_HOOK,
                        generation=o["generation"],
                        reason=g["question"],
                        subject=mount["digest"],
                        options=g["options"],
                        title=f"Decision: {g['gate']} at {at} of {alias}",
                        owner=alias,
                        gate=g["gate"],
                        at=at,
                    )
            if iv["status"] == "open":
                self.paused[alias] = f"waiting for decision {iv['request_id']}"
                return False
            if iv.get("action") != self._approval(g):
                self.paused[alias] = f"decision {iv['request_id']} answered {iv.get('action')}"
                return False
        return True

    @_fenced
    def _exhausted(self, alias: str, what: str, inv: dict, outcome: dict) -> bool:
        """An exhausted or excepted run pauses its owner behind a persisted request; ``retry``
        starts the next invocation attempt. Returns True when a retry may proceed now."""
        attempt = int(inv["binding"]["attempt"])
        iv = self.pl.raise_request(
            f"exhausted:{alias}:{what}:{inv['run']}",
            hook=EXHAUSTED_HOOK,
            generation=attempt,
            reason=f"{what} run ended {outcome['outcome']}: {outcome.get('reason') or ''}".strip(),
            subject=self.pol.exec_mount()["digest"],
            options=["retry", "stop"],
            title=f"{what} of {alias} ended {outcome['outcome']}",
            owner=alias,
            run=inv["run"],
            what=what,
        )
        if iv["status"] == "open":
            self.paused[alias] = f"{what} {outcome['outcome']}; waiting for {iv['request_id']}"
            return False
        if iv.get("action") == "stop":
            self.paused[alias] = f"{what} stopped by {iv.get('answered_by')}"
            return False
        return True

    @_fenced
    def _work_invocation(self, alias: str, o: dict, retry_of: int | None = None) -> dict:
        pid = o["props"].get("process") or WORK_PROCESS
        entry = self.pl.manifest["processes"].get(pid)
        if entry is None:
            raise MomoError("process-not-pinned", f"{alias}: process {pid!r} is not pinned in this run")
        h = self.pl._h(entry["namespace"])
        kw: dict[str, Any] = dict(
            owner=o["id"],
            owner_namespace=self.pol.plan_ns,
            hook=WORK_HOOK,
            plan=self.pol.exec_mount()["name"],
            generation=o["generation"],
            params=o["props"].get("params") or {},
            digest=entry["mount_sha256"],
            by=CONTROLLER,
        )
        if retry_of is not None:
            kw.update(retry=True, expect_attempt=retry_of + 1)
        _recheck(self.run)
        return self.pl._call("invoke", h.invoke, _process_key(self.pl, pid), **kw)

    def _latest_work(self, alias: str, o: dict) -> dict | None:
        pid = o["props"].get("process") or WORK_PROCESS
        h = self.pl._h(self.pl._ns(pid))
        invs = self.pl._call("invocations", h.invocations, o["id"], owner_namespace=self.pol.plan_ns)
        mine = [
            i
            for i in invs["invocations"]
            if i["binding"]["hook"] == WORK_HOOK
            and int(i["binding"].get("generation") or 1) == o["generation"]
        ]
        return max(mine, key=lambda i: int(i["binding"]["attempt"])) if mine else None

    def _leaf(self, alias: str, o: dict) -> dict | None:
        inv = self._latest_work(alias, o)
        if inv is None:
            self.beat("invoke", owner=alias)
            inv = self._work_invocation(alias, o)
        pid = o["props"].get("process") or WORK_PROCESS
        pr = T.ProcRun(pid, inv["run"], self.pl._ns(pid))
        outcome = self.pl._call("run-outcome", self.pl._h(pr.namespace).run_outcome, pr.run)
        if not outcome.get("terminal"):
            self.beat("work", owner=alias, run=pr.run)
            issue = {
                k: o["props"].get(k) for k in ("title", "description", "acceptance") if o["props"].get(k)
            }
            driver = Driver(self.pl, self.workspace, self.worker, alias, deliver=self._deliver)
            driver.controller = self
            if pid == "okf-sync":
                driver.raw_workspace = self.raw_workspace
                mount = self.pol.exec_mount()
                driver.sync_context = dict(
                    owner=o["id"],
                    generation=o["generation"],
                    mount=mount["name"],
                    mount_sha256=mount["digest"],
                    process_run=pr.run,
                )
            try:
                driver.drive(
                    pr,
                    params=lambda show: o["props"].get("params") or {},
                    extra={"owner": alias, "issue": {"alias": alias, **issue}},
                )
            except R.Waiting as wait:
                self.paused[alias] = (
                    f"{wait.request['hook']} {wait.request['request_id']}: {wait.request['review_path']}"
                )
                return None
            return {"kind": "progress", "owner": alias, "action": "work", "run": pr.run}
        if not outcome.get("success"):
            if self._exhausted(alias, WORK_HOOK, inv, outcome):
                self._work_invocation(alias, o, retry_of=int(inv["binding"]["attempt"]))
                return {"kind": "progress", "owner": alias, "action": "retry"}
            return {"kind": "progress", "owner": alias, "action": "paused", "reason": self.paused[alias]}
        return self._finish(alias, o)

    def _finish(self, alias: str, o: dict) -> dict | None:
        """The owner's work and children are done: sealed hooks, then the guarded close."""
        for s in self.pol.sealed_hooks(alias):
            inv = self.pol.hook_invocation(s)
            if inv is None or (inv["run_state"].get("terminal") and not inv["run_state"].get("success")):
                if inv is not None and not self._exhausted(alias, s["hook"], inv, inv["run_state"]):
                    return {
                        "kind": "progress",
                        "owner": alias,
                        "action": "paused",
                        "reason": self.paused[alias],
                    }
                self.beat("hook", owner=alias, hook=s["hook"])
                with self._lease_guard():
                    from .supervision import require_claim

                    require_claim(self.run)
                    s, inv = self.pol.invoke_hook(alias, s["hook"])
            if inv["run_state"].get("success"):
                with self._lease_guard():
                    from .supervision import require_claim

                    require_claim(self.run)
                    self.pol.finish_hook(s, inv)
                continue
            pr = T.ProcRun(s["process"], inv["run"], self.pl._ns(s["process"]))
            self.beat("hook", owner=alias, hook=s["hook"], run=pr.run)
            driver = Driver(self.pl, self.workspace, self.worker, alias, deliver=self._deliver)
            driver.controller = self
            driver.drive(
                pr,
                params=lambda show, s=s: self.pol.hook_params(s, show),
                extra={"owner": alias, "hook": s["hook"], "params": {"run": s["params"], "task": {}}},
                agent_actor="hook-agent",
            )
            with self._lease_guard():
                from .supervision import require_claim

                require_claim(self.run)
                res = self.pol.finish_hook(s, inv)
            return {
                "kind": "progress",
                "owner": alias,
                "action": "hook",
                "hook": s["hook"],
                "outcome": res["outcome"],
            }
        if not self._gate(alias, o, {"close"}, self._active_gates()):
            return {"kind": "progress", "owner": alias, "action": "paused", "reason": self.paused[alias]}
        if self.worker is None:  # the controller agent requests the guarded close (`graph close`)
            raise Deferred({"action": "close", "owner": alias})
        self.beat("close", owner=alias)
        try:
            with self._lease_guard():
                from .supervision import require_claim

                require_claim(self.run)
                self.pol.close(alias)
        except MomoError as e:
            if e.code != "close-guarded":
                raise
            self.paused[alias] = e.message
            return {"kind": "progress", "owner": alias, "action": "paused", "reason": e.message}
        return {"kind": "progress", "owner": alias, "action": "closed"}

    # -- audit -------------------------------------------------------------------------

    @PB.read_scope()
    def attempts(self) -> list[dict]:
        """Every attempt of every process run invoked for the executing mount's owners, read from
        pim (work and hook runs, all invocation attempts)."""
        runs: dict[str, tuple[str, dict]] = {}
        procs = self.pl.manifest["processes"]
        for alias, oid in self.pol._owner_ids().items():
            for pid, entry in procs.items():
                if pid in (P.VALIDATION, P.RESEARCH, P.EXPERIMENT):
                    continue
                h = self.pl._h(entry["namespace"])
                for i in self.pl._call("invocations", h.invocations, oid, owner_namespace=self.pol.plan_ns)[
                    "invocations"
                ]:
                    runs.setdefault(i["run"], (alias, i))
        out = []
        d = self.pl._disp(P.MOMOTRON)
        for run, (alias, i) in runs.items():
            pid = i["binding"]["definition"]["mount"]
            pr = T.ProcRun(pid, run, procs[pid]["namespace"])
            for occ in d.show(pr)["occurrences"]:
                for a in occ.get("attempts") or []:
                    out.append(
                        {
                            "owner": alias,
                            "hook": i["binding"]["hook"],
                            "invocation_attempt": i["binding"]["attempt"],
                            "run": run,
                            "element": occ["element"],
                            "occurrence_kind": occ.get("kind"),
                            **a,
                        }
                    )
        return out


def _process_key(pl: P.Planner, pid: str) -> str:
    h = pl._h(pl._ns(pid))
    for n in pl._call("node-list", h.node_list)["nodes"]:
        if n.get("kind") == "process" and any(
            lb.startswith(f"pim-mount:{pid}@") for lb in n.get("labels", [])
        ):
            return next(lb.split(":", 1)[1] for lb in n["labels"] if lb.startswith("pim-alias:"))
    raise MomoError("process-not-pinned", f"mount {pid!r} holds no process node")


def _alive(pid: int | None) -> bool:
    if type(pid) is not int or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        if sys.platform.startswith("linux"):
            try:
                return Path(f"/proc/{pid}/stat").read_text().rsplit(") ", 1)[1].split()[0] not in ("Z", "X")
            except (OSError, IndexError):
                pass
    except (OSError, ValueError, OverflowError):
        return False
    return True


# ---------------------------------------------------------------------- the launcher


def _controller_doc(run: G.Run, *, allow_stopped=False) -> dict:
    if not allow_stopped:
        from .observer_control import require_active

        require_active(run)
    return _read(run.path / CONTROLLER_FILE) or {"schema": CONTROLLER_SCHEMA, "token": 0}


def _write_controller_doc(run: G.Run, doc: dict) -> None:
    """Replace the controller document while holding the run's controller lock."""
    if getattr(run, "meta", {}).get("control_version") and not (run.path / CONTROLLER_FILE).exists():
        from .observer_control import _save, control

        # Pin any verified pre-launch EDN directory rename before the first launch.
        _save(run, control(run))
    L.atomic_write(run.path / CONTROLLER_FILE, (json.dumps(doc, indent=1, sort_keys=True) + "\n").encode())


@contextlib.contextmanager
def launch_guard(run, *, wait_seconds=0):
    directory = run.path / "controller"
    directory.mkdir(exist_ok=True)
    with contextlib.ExitStack() as stack:
        deadline = time.monotonic() + wait_seconds
        while True:
            try:
                stack.enter_context(_exclusive_lock(directory, blocking=False))
                break
            except BlockingIOError as exc:
                if not wait_seconds or time.monotonic() >= deadline:
                    raise MomoError("controller-busy", "launch or publish in progress") from exc
                time.sleep(0.02)
        yield


def reject_native(doc):
    launch = doc.get("native") or {}
    if (
        launch.get("phase") == "starting"
        and launch["deadline"] > time.time()
        and (not launch.get("pid") or launch["host"] != platform.node() or _alive(launch["pid"]))
    ):
        raise MomoError("controller-busy", "native controller starting")
    if (
        launch.get("phase") == "running"
        and (launch["host"] != platform.node() or _alive(launch["pid"]))
        and (doc.get("lease") or {}).get("expires", 0) > time.time()
    ):
        raise MomoError("controller-busy", "native controller running")


def active_prompt(run: G.Run) -> dict | None:
    """The controller prompt that is still running (its acpx process is alive), if any."""
    with _controller_lock(run):
        return _active_prompt(_controller_doc(run))


def read_turn_proof(fd):
    if fd is None:
        return None
    try:
        with os.fdopen(fd, "rb", buffering=0) as stream:
            return stream.read(33)
    except (OSError, ValueError):
        _deny_turn()


def _deny_turn() -> NoReturn:
    raise MomoError("controller-unauthorized", "current controller turn required")


def _turn_digest(run, prompt, sessions, proof, expires):
    identity = [
        expires,
        str(run.plan.project_root.resolve()),
        str(run.path.resolve()),
        run.run_id,
        run.meta["store"],
        str(sessions.cwd),
        sessions.agent,
        sessions.model,
        sessions.name(CONTROLLER),
        {
            key: prompt[key]
            for key in (
                "mode",
                "protocol",
                "prompt_id",
                "pid",
                "tick",
                "boot",
                "host",
                "sessions",
                "worker_timeout",
                "controller_timeout",
                "started_at",
            )
        },
    ]
    return hmac.digest(proof, T.canonical(identity), "sha256").hex()


def _check_turn(ctl, doc, proof):
    from .observer_control import check_generation

    p = _active_prompt(doc)
    if p:
        check_generation(
            ctl.run, p.get("control_generation", 1 if ctl.run.meta.get("control_version") else 0)
        )
    turn = doc.get("turn") or {}
    if not p or not proof or len(proof) != 32 or not p.get("tick") or not p.get("boot"):
        _deny_turn()
    if doc.get("sessions") != {role: ctl.sessions.name(role) for role in ROLES}:
        _deny_turn()
    session = ctl.sessions.receipt(CONTROLLER) or {}
    native = session.get("native") or {}
    expected = p.get("sessions", {}).get(CONTROLLER) or {}
    if session.get("session_name") != ctl.owner or any(
        native.get(k) != v for k, v in expected.items() if k != "name"
    ):
        _deny_turn()
    if (
        doc.get("mode") != "agent"
        or doc.get("protocol") != 1
        or p.get("mode") != "agent"
        or p.get("protocol") != 1
        or doc.get("worker_timeout") != p.get("worker_timeout")
        or turn.get("expires", 0) <= time.time()
        or (ctl.token is not None and turn.get("fence") != ctl.token)
        or doc.get("controller_timeout") != p.get("controller_timeout")
        or doc.get("launch_run_id") != ctl.run.run_id
        or p.get("boot") != boot()
        or not hmac.compare_digest(
            turn.get("verifier", ""), _turn_digest(ctl.run, p, ctl.sessions, proof, turn["expires"])
        )
    ):
        _deny_turn()
    return p


def _authorize_turn(ctl, doc, args, proof):
    run = ctl.run
    owned = any(k in doc for k in ("mode", "native", "prompts", "prompt", "turn", "protocol"))
    if not owned and not any((run.path / "controller").glob("*/receipt.json")):
        if proof is not None or args.launch_prompt_id:
            _deny_turn()
        return
    p = _check_turn(ctl, doc, proof)
    if (
        select_controller(run, doc, None) != "agent"
        or ctl.pl.store.store_identity()["store_id"] != run.meta["store"]["store_uuid"]
    ):
        _deny_turn()
    denials.verified(p)
    fence = doc["turn"].get("fence")
    ctl.lease_pid = p["pid"]
    if fence is None and args.action != "controller-step":
        _deny_turn()
    if fence is not None:
        ctl.token = fence
        ctl._require_lease(doc, time.time())
    _check_command(run, doc, args, p, fence)


def _check_command(run, doc, args, p, fence):
    current = doc.get("current") or {}
    if args.action == "dispatch":
        _dispatch_timeout(run, args.launch_prompt_id, args.timeout)
        if args.launch_prompt_id != p["prompt_id"] or current.get("attempt") != args.attempt:
            _deny_turn()
    if args.action == "close" and current.get("owner") != args.owner:
        _deny_turn()
    if (
        args.controller is not None
        or args.controller_timeout is not None
        or args.wait_timeout is not None
        or args.wait
    ):
        _deny_turn()
    if args.action != "dispatch" and (args.timeout is not None or args.launch_prompt_id):
        _deny_turn()
    if args.action == "controller-step":
        if args.max_steps != 500:
            _deny_turn()
        if fence is not None and doc.get("phase") in ("decided", "executing", "step", "dispatch"):
            _deny_turn()
    elif fence is None or doc.get("phase") != "decided" or current.get("action") != args.action:
        _deny_turn()


def _active_prompt(doc: dict) -> dict | None:
    p = doc.get("prompt")
    if not p or p.get("exit") is not None or p.get("host") != platform.node() or not _alive(p.get("pid")):
        return None
    if p.get("tick") is not None and (p.get("boot") != boot() or process_identity(p.get("pid")) != p["tick"]):
        return None
    return p


def state_digest(pl: P.Planner) -> str:
    view = observe(pl)
    return hashlib.sha256(
        T.canonical(
            {"graph": view["graph"], "interventions": [i["request_id"] for i in view["interventions"]]}
        )
    ).hexdigest()


def _launch_timeout(run, doc):
    prompt = doc.get("prompt") or {}
    if not isinstance(prompt, dict) or not isinstance(doc.get("prompts", []), list):
        raise MomoError("usage", "invalid controller launch record")
    if (
        "worker_timeout" not in doc
        and "worker_timeout" not in prompt
        and "worker_timeout_source" not in doc
        and "worker_timeout_source" not in prompt
        and "launch_run_id" not in doc
        and "launch_run_id" not in prompt
    ):
        for receipt in (run.path / "controller").glob("prompt-*/receipt.json"):
            if "worker_timeout" in (_read(receipt) or {}):
                raise MomoError("usage", "missing controller launch timeout record")
        return None
    pinned = doc.get("worker_timeout")
    if (
        doc.get("launch_run_id") != run.run_id
        or prompt.get("launch_run_id") != run.run_id
        or type(pinned) is not int
        or not 0 < pinned <= 2147483527
        or type(prompt.get("worker_timeout")) is not int
        or pinned != prompt["worker_timeout"]
        or not prompt.get("prompt_id")
        or (doc.get("prompts") or [None])[-1] != prompt["prompt_id"]
    ):
        raise MomoError("usage", "invalid controller launch timeout record")
    return pinned


def _dispatch_timeout(run, launch_prompt_id, requested):
    doc = _controller_doc(run)
    native = doc.get("native") or {}
    if (
        launch_prompt_id
        and launch_prompt_id == native.get("launch_id")
        and native.get("phase") == "running"
        and native["pid"] == os.getpid()
        and native["run_id"] == run.run_id
        and native["store_uuid"] == run.meta["store"]["store_uuid"]
    ):
        return native["worker_timeout"]
    pinned = _launch_timeout(run, doc)
    if launch_prompt_id is not None and (pinned is None or launch_prompt_id != doc["prompt"]["prompt_id"]):
        raise MomoError("usage", "stale controller launch")
    if pinned is not None and requested not in (None, pinned):
        raise MomoError("usage", "dispatch conflicts with controller launch")
    return pinned or requested or 1800


def seconds(value):
    if not value.isascii() or not value.isdecimal() or not 0 < int(value) <= 2147483527:
        raise ValueError("expected positive whole seconds")
    return int(value)


def budget_args(p):
    p.add_argument(
        "--controller",
        choices=("native", "agent"),
        help="first launch defaults to native (local loop, worker only). Agent prompts both sessions. Later launches reuse the pinned mode",
    )
    p.add_argument("--timeout", type=seconds, help="seconds per worker prompt")
    p.add_argument(
        "--controller-timeout",
        type=seconds,
        default=None,
        help="agent only: seconds per controller prompt (default 1800)",
    )
    p.add_argument(
        "--wait-timeout",
        type=seconds,
        help="caller only, leaves execution running (native waits indefinitely, agent adds 120 s to its turn by default)",
    )


def controller_packet(
    pl: P.Planner, sessions: Sessions, workspace: Path, prompt_id: str, timeout=1800
) -> dict:
    """The attempt-scoped controller packet: the run, the pinned role and the only verbs the
    controller may use to change the graph (argv templates; ``{attempt}``/``{owner}`` filled in)."""
    run = pl.run
    base = [*entry_argv(os.environ.get("MOMOTRON_PYTHON")), "graph"]
    tail = [str(run.plan.path), "--run", run.run_id, "--project", str(run.plan.project_root)]
    raw_workspace = os.path.join(Path.cwd(), getattr(pl, "sync_workspace", workspace))
    ws = ["--workspace", raw_workspace, "--acpx-agent", sessions.agent]
    if sessions.model:
        ws += ["--model", sessions.model]
    disp = pl._disp(P.MOMOTRON)
    return {
        "schema": CONTROLLER_PACKET_SCHEMA,
        "kind": "controller",
        "prompt_id": prompt_id,
        "plan": run.plan.name,
        "run_id": run.run_id,
        "plan_dir": str(run.plan.path),
        "plan_given": str(run.plan.given_path),
        "project": str(run.plan.project_root),
        "project_given": str(run.plan.given_project_root),
        "run_dir": str(run.path),
        "store": run.meta["store"]["dsn"],
        "heartbeat": str(run.path / CONTROLLER_FILE),
        "workspace": str(Path(workspace).resolve()),
        "workspace_given": raw_workspace,
        "sessions": {r: sessions.name(r) for r in ROLES},
        "state_sha256": state_digest(pl),
        "role": disp._role(CONTROLLER_PROCESS, CONTROLLER_ROLE),
        "verbs": {
            "step": [*base, "controller-step", *tail, *ws],
            "dispatch": [
                *base,
                "dispatch",
                *tail,
                *ws,
                "--attempt",
                "{attempt}",
                "--launch-prompt-id",
                prompt_id,
                "--timeout",
                str(timeout),
            ],
            "close": [*base, "close", *tail, *ws, "--owner", "{owner}"],
            "observe": [*base, "observe", *tail],
        },
        "allowed_verbs": ["controller-step", "dispatch", "close", "observe"],
    }


@PB.read_scope()
def _controller_expired(log):
    """Only an explicit adapter timeout event establishes the cause of an exit."""
    if not log.is_file():
        return False
    with log.open("rb") as stream:
        stream.seek(max(0, log.stat().st_size - 65536))
        for line in reversed(stream.readlines()):
            try:
                event = json.loads(line)
            except (ValueError, UnicodeError):
                continue
            if isinstance(event, dict) and event.get("type") == "error":
                return event.get("code") in ("TIMEOUT", "PROMPT_TIMEOUT", "ACPX_TIMEOUT")
    return False


def _invalid_controller() -> NoReturn:
    raise MomoError("controller-pin", "invalid or inconsistent controller mode and protocol")


def _receipt_mode(row):
    if not isinstance(row, dict):
        _invalid_controller()
    if "mode" in row or "protocol" in row:
        if (
            row.get("mode") not in ("native", "agent")
            or type(row.get("protocol")) is not int
            or row["protocol"] != 1
        ):
            _invalid_controller()
        return row["mode"]
    # The first two-session transport predates the separate worker clock.
    sessions = row.get("sessions")
    if row.get("prompt_id") and isinstance(sessions, dict) and set(ROLES) <= sessions.keys():
        return "agent"
    _invalid_controller()


def _prompt_history(run):
    return sorted(path.parent.name for path in (run.path / "controller").glob("prompt-*/receipt.json"))


def select_controller(run, doc, requested):
    """Only a fresh execution may select a mode. Legacy prompts identify agent runs."""
    pinned = _receipt_mode(doc) if "mode" in doc or "protocol" in doc else None
    if doc.get("native") and (doc.get("prompt") or doc.get("prompts")):
        _invalid_controller()
    latest = doc.get("native") or doc.get("prompt")
    if latest is not None:
        previous = _receipt_mode(latest)
        if not pinned and ("mode" in latest or "protocol" in latest):
            _invalid_controller()
        if pinned and pinned != previous:
            _invalid_controller()
        pinned = previous
    elif pinned or doc.get("prompts"):
        _invalid_controller()
    history = _prompt_history(run)
    if history:
        if pinned == "native" or (doc.get("prompts") and doc["prompts"] != history):
            _invalid_controller()
        pinned = "agent"
    current_id = None
    if latest:
        current_id = latest.get("launch_id") if pinned == "native" else latest.get("prompt_id")
        if not current_id or (pinned == "agent" and (not history or history[-1] != current_id)):
            _invalid_controller()
    seen = False
    for path in (run.path / "controller").glob("*/receipt.json"):
        saved = _read(path)
        if (
            saved is None
            or _receipt_mode(saved) != pinned
            or path.parent.name != (saved.get("launch_id") or saved.get("prompt_id"))
        ):
            _invalid_controller()
        if pinned == "native" and (
            saved.get("run_id") != run.run_id
            or saved.get("store_uuid") != run.meta["store"]["store_uuid"]
            or type(saved.get("worker_timeout")) is not int
            or not 0 < saved["worker_timeout"] <= 2147483527
        ):
            _invalid_controller()
        if latest is not None and path.parent.name == current_id:
            seen = True
            if any(
                latest.get(key) != saved.get(key)
                for key in (
                    "mode",
                    "protocol",
                    "worker_timeout",
                    "worker_timeout_source",
                    "launch_run_id",
                    "run_id",
                    "store_uuid",
                )
            ):
                _invalid_controller()
        elif not latest and ("mode" in saved or "protocol" in saved):
            _invalid_controller()
    if latest and not seen:
        _invalid_controller()
    if pinned and requested and pinned != requested:
        raise MomoError("controller-conflict", f"run {run.run_id} uses --controller {pinned}")
    return pinned or requested or "native"


class _StoreSelection(NamedTuple):
    project: Path
    plan: Path
    state: Path
    directory: Path
    store: Path
    dsn: str
    uuid: str


def _store_selection(run: G.Run) -> _StoreSelection:
    plan = run.plan
    record = run.meta.get("store")
    if not isinstance(record, dict) or not record.get("dsn") or not record.get("store_uuid"):
        raise MomoError("store-mismatch", "Missing run store identity")
    return _StoreSelection(
        plan.project_root,
        plan.path,
        plan.state_base,
        run.path,
        run.store_dir,
        record["dsn"],
        record["store_uuid"],
    )


def _final_observation(pl, pinned, pdir):
    """Read only the launch store after the agent has released its prompt."""
    run = pl.run
    PB.discard_read_view()
    try:
        selected = run.plan.run(run.run_id)
        if _store_selection(selected) != pinned:
            raise MomoError("store-mismatch", "Run store selection changed during the controller prompt")
        with G.open_run_store(pl.pim, selected) as store:
            if store.store_identity()["store_id"] != pinned.uuid:
                raise MomoError(
                    "store-identity-mismatch", "Live store identity differs from the launch store"
                )
            fresh = P.Planner(selected, pl.pim, store)
            fresh.research_workspace = pl.research_workspace
            if hasattr(pl, "sync_workspace"):
                fresh.sync_workspace = pl.sync_workspace
            return observe(fresh)
    except MomoError as exc:
        exc.detail.update(
            stage="final-observation",
            run_id=run.run_id,
            prompt_id=pdir.name,
            receipt=str((pdir / "receipt.json").relative_to(run.path)),
        )
        cause = "The store stayed locked during the final read." if exc.code == "store-busy" else exc.message
        exc.message = (
            f"Final outcome unknown. Inspect graph observe PLAN --run {run.run_id} "
            f"in the original project. {cause}"
        )
        raise
    finally:
        PB.discard_read_view()


@contextlib.contextmanager
def _prepared_launch(pl, sessions, controller, workspace=None, require_linked_worktree=False):
    from .observer_control import capture_generation, check_generation

    run = pl.run
    generation = getattr(pl, "control_generation", None)
    if generation is None:
        generation = capture_generation(run)
    with launch_guard(run):
        with _controller_lock(run):
            check_generation(run, generation)
            doc = _controller_doc(run)
            from .service_launch import authority_locked
            from .supervision import require_claim

            require_claim(run)
            authority_locked(run, None)
            select_controller(run, doc, controller)
            reject_native(doc)
            if _active_prompt(doc):
                raise MomoError("controller-busy", "controller prompt still active")
            _reject_live_lease(doc)
            # A surviving writer or a recovery hold must not touch either session.
            if refusal := recovery_gate(pl, doc):
                yield refusal
                return
            from .worktree import verify

            verify(run, workspace, doc=doc, require=require_linked_worktree)
        records = {role: sessions.ensure(role) for role in ROLES}
        with _controller_lock(run):
            check_generation(run, generation)
            yield records


def _reject_live_lease(doc):
    lease = doc.get("lease") or {}
    if lease.get("expires", 0) > time.time() and (
        lease.get("host") != platform.node() or _alive(lease.get("pid"))
    ):
        raise MomoError("controller-busy", "live controller lease")


def launch_controller(
    pl: P.Planner,
    sessions: Sessions,
    workspace: Path,
    *,
    timeout=None,
    wait: bool = False,
    controller_timeout=None,
    wait_timeout=None,
    controller=None,
    require_linked_worktree=False,
    service_ticket=None,
) -> dict:
    """Select the pinned execution protocol before starting either controller."""
    run = pl.run
    from .worktree import probe, verify

    state = _controller_doc(run)
    if require_linked_worktree or "worktree" in state or verify(run, workspace, doc=state):
        if "okf-sync" in getattr(pl, "manifest", {}).get("processes", {}):
            T.okf_sync.workspace_path(getattr(pl, "sync_workspace", workspace))
        workspace = Path(probe(workspace)["root"])
        pl.sync_workspace = workspace
        pl.research_workspace = workspace
        sessions.cwd = workspace
    controller = select_controller(run, state, controller)
    if controller == "native":
        from .native_controller import launch

        if controller_timeout is not None or (wait_timeout is not None and not wait):
            raise MomoError("usage", "native accepts only a caller timeout with wait")
        return launch(
            pl,
            sessions,
            workspace,
            timeout,
            wait,
            wait_timeout,
            require_linked_worktree,
            service_ticket=service_ticket,
        )
    controller_timeout = 1800 if controller_timeout is None else controller_timeout
    with _prepared_launch(pl, sessions, controller, workspace, require_linked_worktree) as records:
        if "result" in records:
            return records
        select_controller(run, _controller_doc(run), controller)
        doc = _controller_doc(run)
        reject_native(doc)
        if refusal := recovery_gate(pl, doc):
            return refusal
        pinned = _store_selection(run)
        if wait and pl.store.store_identity()["store_id"] != pinned.uuid:
            raise MomoError("store-identity-mismatch", "The launch store differs from the recorded run")
        proc, receipt, pdir = _launch_prompt(
            pl, sessions, workspace, timeout, controller_timeout, wait_timeout, wait, records
        )
    if not wait:
        return {"result": "ok", "action": "launched", "receipt": receipt}
    PB.discard_read_view()
    try:
        rc = proc.wait(timeout=receipt["wait_timeout"])
    except subprocess.TimeoutExpired:
        waiting = {**receipt, "wait_expiry": "caller-wait-timeout", "wait_ended_at": _now()}
        with _controller_lock(run):
            doc = _controller_doc(run)
            current = doc.get("prompt") or {}
            if current.get("prompt_id") == receipt["prompt_id"]:
                current.update(wait_expiry=waiting["wait_expiry"], wait_ended_at=waiting["wait_ended_at"])
                _write_controller_doc(run, doc)
                waiting = current
            T._write_json(pdir / "receipt.json", waiting)
        return {
            "result": "in-progress",
            "reason": "caller-wait-timeout",
            "receipt": waiting,
            **wait_progress(pl),
        }
    receipt.update(exit=rc, ended_at=_now())
    if rc and _controller_expired(pdir / "acpx.log"):
        receipt["controller_expiry"] = "controller-timeout"
    with _controller_lock(run):
        from .observer_control import check_generation

        check_generation(run, receipt.get("control_generation", 0))
        doc = _controller_doc(run)
        T._write_json(pdir / "receipt.json", receipt)
        if (doc.get("prompt") or {}).get("prompt_id") == receipt["prompt_id"]:
            doc["prompt"] = receipt
            _write_controller_doc(run, doc)
    view = _final_observation(pl, pinned, pdir)
    done = all(g["closed"] for g in view["graph"].values())
    result = (
        "completed"
        if done
        else "blocked-human"
        if view["result"] == "blocked-human"
        else "failed"
        if rc
        else "in-progress"
    )
    return {
        "result": result,
        "action": "waited",
        "receipt": receipt,
        **({"expiry": receipt["controller_expiry"]} if "controller_expiry" in receipt else {}),
        "observe": view,
        **({"dispatch": view["dispatch"]} if "dispatch" in view else {}),
        **({"recovery": view["recovery"]} if "recovery" in view else {}),
        "redactions": view.get("redactions", []),
        **({"redaction_warning": view["redaction_warning"]} if "redaction_warning" in view else {}),
        **(
            {"reason": view["reason"], "rejected_gates": view["rejected_gates"]}
            if "rejected_gates" in view
            else {}
        ),
    }


def recovery_gate(pl, doc):
    """Check interrupted effects under launch and controller exclusion before reserving work."""
    if _active_prompt(doc):
        return None
    from .observer_delivery import verification_gate

    return verification_gate(pl, doc) or recovery.preflight(pl, doc)


def guard_dispatch(run, doc):
    info = activity(run, doc, bool(_active_prompt(doc)))
    if hold := recovery.held(run, doc):
        raise MomoError("controller-busy", "worker recovery on hold", recovery=hold)
    if not info or info["reason"] == "completion-awaiting-validation":
        return
    raise MomoError("controller-busy", "inspect interrupted dispatch", dispatch=info)


def _launch_prompt(
    pl: P.Planner, sessions: Sessions, workspace: Path, timeout, controller_timeout, wait_timeout, wait, recs
) -> tuple[subprocess.Popen, dict, Path]:
    """Launch and register one prompt while the caller holds the controller lock."""
    run = pl.run
    doc = _controller_doc(run)
    _reject_live_lease(doc)
    busy = _active_prompt(doc)
    if busy:
        raise MomoError(
            "controller-busy",
            f"controller prompt {busy['prompt_id']} (pid {busy['pid']}) is still running",
            **busy,
        )
    if not doc.get("prompts"):
        doc["prompts"] = _prompt_history(run)
    n = len(doc.get("prompts") or []) + 1
    from .observer_control import capture_generation

    generation = capture_generation(run)
    prompt_id = f"prompt-{n:03d}"
    previous = _launch_timeout(run, doc)
    pdir = run.path / "controller" / prompt_id
    pdir.mkdir(parents=True, exist_ok=True)
    effective = timeout if timeout is not None else previous or 1800
    grace = 120 if wait and wait_timeout is None else 0
    budgets = dict(
        launch_run_id=run.run_id,
        worker_timeout=effective,
        previous_worker_timeout=previous,
        worker_timeout_source="explicit"
        if timeout is not None
        else "inherited"
        if previous is not None
        else "default",
        controller_timeout=controller_timeout,
        wait_timeout=(wait_timeout or controller_timeout + grace) if wait else None,
        wait_grace=grace,
    )
    from .worktree import verify

    evidence = verify(run, sessions.cwd, doc=doc)
    packet = controller_packet(pl, sessions, workspace, prompt_id, effective)
    packet.update(budgets)
    T._write_json(pdir / "packet.json", packet)
    private = Path(tempfile.mkdtemp(prefix="momotron-turn-", dir="/tmp"))
    grant = private / "proof"
    proof = os.urandom(32)
    prompt = pdir / "prompt.md"
    prompt.write_text(
        "You are the controller session of a Momotron graph run.\n"
        f"Read the controller packet at: {pdir / 'packet.json'}\n"
        f"For every mutation append --controller-fd 0 and redirect stdin from: {grant}\n"
        "Follow the role instructions in it (`role.text`) and change the graph only through its `verbs`.\n",
        encoding="utf-8",
    )
    PB.discard_read_view()
    verify(run, sessions.cwd, doc=doc)
    proc = sessions.launch(CONTROLLER, prompt, controller_timeout, pdir / "acpx.log", parent="execute")
    receipt = {
        **evidence,
        "mode": "agent",
        "protocol": 1,
        "control_generation": generation,
        **budgets,
        "prompt_id": prompt_id,
        "pid": proc.pid,
        "tick": process_identity(proc.pid),
        "boot": boot(),
        "host": platform.node(),
        "started_at": _now(),
        "packet": str(pdir / "packet.json"),
        "log": str(pdir / "acpx.log"),
        "heartbeat_file": str(run.path / CONTROLLER_FILE),
        "sessions": {
            r: {
                "name": rec["session_name"],
                "acpx_record_id": rec["native"].get("acpx_record_id"),
                "acp_session_id": rec["native"].get("acp_session_id"),
                "agent_session_id": rec["native"].get("agent_session_id"),
            }
            for r, rec in recs.items()
        },
        "exit": None,
    }
    expires = time.time() + controller_timeout
    doc["turn"] = dict(verifier=_turn_digest(run, receipt, sessions, proof, expires), expires=expires)
    T._write_json(pdir / "receipt.json", receipt)
    if evidence:
        doc["worktree"]["launches"] = sorted([*doc["worktree"]["launches"], prompt_id])
    doc.update(
        mode="agent",
        protocol=1,
        **budgets,
        prompt=receipt,
        prompts=[*(doc.get("prompts") or []), prompt_id],
        sessions=packet["sessions"],
    )
    _write_controller_doc(run, doc)
    _publish_grant(grant, proof, proc, controller_timeout, run, prompt_id)
    return proc, receipt, pdir


def _publish_grant(grant, proof, proc, timeout, run, prompt_id):
    # The launcher can exit immediately. A detached janitor owns just this private
    # directory, never a path supplied by the run document or a reused session.
    try:
        with grant.with_suffix(".new").open("xb") as stream:
            os.fchmod(stream.fileno(), 0o600)
            stream.write(proof)
        grant.with_suffix(".new").rename(grant)
        from .observer_shutdown import launch

        def start_poller():
            return subprocess.Popen(
                [
                    sys.executable,
                    "-I",
                    "-S",
                    "-c",
                    _REAP_TURN,
                    str(proc.pid),
                    str(timeout),
                    str(run.path / "control.json"),
                    str(run.run_id),
                ],
                cwd=grant.parent,
                start_new_session=True,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )

        launch(run, "turn-poller", start_poller, turn=prompt_id)
    except OSError:
        proc.terminate()
        grant.unlink(missing_ok=True)
        grant.with_suffix(".new").unlink(missing_ok=True)
        grant.parent.rmdir()
        raise


_REAP_TURN = """
import json, os, signal, sys, time
signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
pid = int(sys.argv[1])
end = time.monotonic() + int(sys.argv[2])
try:
    while time.monotonic() < end:
        if os.path.isfile(sys.argv[3]):
            with open(sys.argv[3]) as stream:
                control = json.load(stream)
            if control.get('run_id') != sys.argv[4] or control.get('stop'):
                break
        os.kill(pid, 0)
        if sys.platform.startswith('linux'):
            with open(f'/proc/{pid}/stat') as stat:
                if stat.read().rsplit(') ', 1)[1].split()[0] in ('Z', 'X'):
                    break
        time.sleep(0.1)
except ProcessLookupError:
    pass
finally:
    os.unlink('proof')
    os.rmdir(os.getcwd())
"""


def finish_prompt(run: G.Run) -> None:
    """Record the exit of a controller prompt whose process has ended (best effort)."""
    with _controller_lock(run):
        doc = _controller_doc(run)
        p = doc.get("prompt")
        if p and p.get("exit") is None and p.get("host") == platform.node() and not _alive(p.get("pid")):
            if _controller_expired(run.path / "controller" / p["prompt_id"] / "acpx.log"):
                p["controller_expiry"] = "controller-timeout"
            p["exit"] = "ended"
            _write_controller_doc(run, doc)


# ------------------------------------------------------------------------- observer


def wait_progress(pl):
    doc = _controller_doc(pl.run)
    native = doc.get("native") or {}
    live = bool(_active_prompt(doc)) or (
        native.get("phase") == "running"
        and native.get("host") == platform.node()
        and process_state(native.get("pid"), native.get("tick")) == "live"
    )
    progress = activity(pl.run, doc, live)
    return {"dispatch": progress, "controller_state": "running" if live else "lost"} if progress else {}


@PB.read_scope()
def observe(pl: P.Planner, now: float | None = None, *, compact: bool = False) -> dict:
    """The foreground observer's view (read-only): controller heartbeat and health, graph state,
    outstanding intervention requests and the recorded sessions."""
    run = pl.run
    now = time.time() if now is None else now
    try:
        ctl = json.loads(read_record(run.path / CONTROLLER_FILE, 16 * 1024 * 1024))
        if not isinstance(ctl, dict):
            ctl = {}
    except (OSError, ValueError, RecursionError):
        ctl = {}
    for key in ("current", "lease", "prompt", "native", "worker_starts"):
        if ctl.get(key) is not None and not isinstance(ctl[key], dict):
            ctl[key] = {}
    if type(ctl.get("heartbeat")) not in (float, int):
        ctl["heartbeat"] = None
    if ctl.get("lease") and type(ctl["lease"].get("expires")) not in (float, int):
        ctl["lease"] = None
    beat = ctl.get("heartbeat")
    lease = ctl.get("lease")
    prompt = ctl.get("prompt") or {}
    live = bool(prompt) and prompt.get("exit") is None and _alive(prompt.get("pid"))
    native = ctl.get("native") or {}
    if native.get("phase") in ("starting", "running"):
        live = native.get("host") != platform.node() or _alive(native.get("pid"))
    if beat is None:
        health = "unknown" if not live else "healthy"
    elif lease is None and not live:
        health = "stopped"
    elif not live and (
        (lease or {}).get("expires", 0) <= now
        or not ((lease or {}).get("host") != platform.node() or _alive((lease or {}).get("pid")))
    ):
        health = "lost"
    elif now - beat <= 300.0:
        health = "healthy"
    elif now - beat <= 900.0:
        health = "quiet"
    else:
        health = "stalled"
    # state: a controller prompt is running, or nothing drives the run (stopped / lost)
    state = "running" if live else ("lost" if health == "lost" else "stopped")
    launch = native if native.get("phase") in ("starting", "running") else prompt
    if launch and "tick" in launch and launch.get("exit") is None:
        identity = (
            process_state(launch.get("pid"), launch.get("tick"))
            if launch.get("host") == platform.node() and launch.get("boot") == boot()
            else "unknown"
        )
        if identity != "live":
            live = False
            if identity == "unknown":
                state = health = "unknown"
            elif lease:
                state = health = "lost"
    progress = activity(run, ctl, live)
    if progress and not live and health != "unknown":
        state = health = "lost"
    if progress and not live and progress["reason"] == "surviving-dispatch":
        state = "surviving-dispatch"
        health = "lost"
    c = Controller(pl, run.path, lambda p: None)
    st = c.state()
    sessions = {r: recovery.session(run, r) for r in ROLES} if not compact else {}
    ivs, refusals = c._decision_state(st)
    result = {
        "result": "blocked-human" if ivs or refusals else "ok",
        **({"reason": "gate-rejected", "rejected_gates": refusals} if refusals else {}),
        "interventions": ivs,
    }
    result.update(Q.notice(c))
    if progress:
        decision = recovery.view(run, ctl, progress)
        if decision:
            result["recovery"] = decision
            if decision["decision"] == "hold":
                progress["next_action"] = decision["next_action"]
                if recovery.held(run, ctl):
                    progress["reason"] = decision["reason"]
        result["dispatch"] = progress

    if compact:
        tasks = [o for o in st.values() if o["kind"] == "task"]
        return {
            **result,
            "controller": {"health": health, "state": state, "phase": ctl.get("phase")},
            "current_owner": (ctl.get("current") or {}).get("owner"),
            "closed_tasks": sum(o["closed"] for o in tasks),
            "total_tasks": len(tasks),
            "all_owners_closed": bool(st) and all(o["closed"] for o in st.values()),
        }
    return {
        **result,
        "controller": {
            "health": health,
            "state": state,
            "prompt": {k: prompt.get(k) for k in ("prompt_id", "pid", "started_at", "exit")}
            if prompt
            else None,
            "lease": lease,
            "owner": (lease or {}).get("owner"),
            "token": ctl.get("token"),
            "phase": ctl.get("phase"),
            "launch": ctl.get("native"),
            "reason": (ctl.get("native") or {}).get("reason"),
            "current": ctl.get("current"),
            "heartbeat_at": ctl.get("heartbeat_at"),
            "age_seconds": None if beat is None else round(now - beat, 1),
            "restarts": ctl.get("restarts", 0),
        },
        **secrets.report(run.path),
        "mount": c.pol.exec_mount().get("name"),
        "graph": {
            a: {
                "kind": o["kind"],
                "closed": o["closed"],
                "ready": o["ready"],
                "open_children": o["open_children"],
            }
            for a, o in sorted(st.items())
        },
        "sessions": {r: (s or {}).get("session_name") for r, s in sessions.items()},
        "hint": "answer with `momotron graph answer <plan> --request R --generation G --choice C --actor NAME`"
        if ivs
        else None,
    }
