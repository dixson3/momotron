"""Command and acpx adapters and the agent controller (REQ-MOMO-008).

* ``command`` — launch a configured argv (a fresh harness session) per attempt, synchronously,
  with a finite timeout. ``{packet}``, ``{result}`` and ``{cwd}`` are substituted inside argv
  elements; nothing is passed through a shell.
* ``acpx`` — launch one named acpx session per attempt **in the background**. A dispatch
  intent receipt is committed before launch and completed with the pid after it, so a crash
  in between is an *ambiguous dispatch* that resume blocks for human reconciliation.

Herdr is a future adapter; nothing here depends on it.
"""

from __future__ import annotations

import contextlib
import json
import os
import platform
import shutil
import signal
import subprocess
import time
from pathlib import Path

from . import ledger as L
from . import sessions as S
from . import skill_root
from .adapters import Adapter
from .errors import MomoError

PROMPT = """You are executing one node of a momotron plan as a fresh session.
Read the context packet at: {packet}
It contains your role, the node description, dependency outputs, the working directory,
allowed operations and the result schema. Use nothing from any prior conversation.
When finished, write the result JSON to: {result}
Put any files you produce in: {artifacts}
{permissions}
"""


def render_prompt(claimed: dict) -> str:
    """The outer prompt for a fresh-session adapter; permissions come from the packet's own
    write_scope, identical to the packet instructions (REQ-MOMO-007.c1)."""
    from .runner import permission_text

    packet = claimed["packet"]
    return PROMPT.format(
        packet=claimed["packet_path"],
        result=packet["result_path"],
        artifacts=packet["artifact_dir"],
        permissions=permission_text(packet),
    )


def _subst(argv: list[str], mapping: dict[str, str]) -> list[str]:
    out = []
    for a in argv:
        for k, v in mapping.items():
            a = a.replace(k, v)
        out.append(a)
    return out


def _alive(pid: int | None) -> bool:
    if not pid:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    try:  # a zombie child we started is not alive
        wpid, _ = os.waitpid(pid, os.WNOHANG)
        return wpid == 0
    except ChildProcessError:
        return True


def _interrupt(bundle, aid: str, reason: str) -> None:
    bundle.ledger().transact(lambda s: L.interrupt(s, aid, reason), event=f"{aid} interrupted: {reason}")


class CommandAdapter(Adapter):
    name = "command"

    def __init__(self, cfg: dict | None):
        self.cfg = cfg

    def preflight(self) -> None:
        if not self.cfg or not self.cfg.get("argv"):
            raise MomoError(
                "adapter-unavailable",
                "command adapter is not configured: set command_adapter.argv in "
                '.momotron/config.json, e.g. ["claude", "-p", "Follow the packet at {packet}"]',
            )
        exe = self.cfg["argv"][0]
        if not (shutil.which(exe) or Path(exe).is_file()):
            raise MomoError("adapter-unavailable", f"command adapter executable {exe!r} not found on PATH")

    def dispatch(self, bundle, claimed: dict) -> str:
        packet = claimed["packet"]
        prompt = Path(claimed["packet_path"]).with_name("prompt.txt")
        prompt.write_text(render_prompt(claimed), encoding="utf-8")
        mapping = {
            "{packet}": claimed["packet_path"],
            "{result}": packet["result_path"],
            "{cwd}": packet["working_dir"],
            "{artifacts}": packet["artifact_dir"],
            "{prompt}": str(prompt),
        }
        cfg = self.cfg or {}  # preflight guarantees a configured argv
        argv = _subst(cfg["argv"], mapping)
        timeout = cfg.get("timeout", 3600)
        aid = claimed["attempt"]
        bundle.ledger().transact(
            lambda s: L.set_receipt(s, aid, {"adapter": "command", "phase": "launching", "argv0": argv[0]})
        )
        log = Path(packet["result_path"]).with_name("adapter.log")
        with open(log, "wb") as fh:
            proc = subprocess.Popen(
                argv, cwd=packet["working_dir"], stdout=fh, stderr=subprocess.STDOUT, start_new_session=True
            )
            bundle.ledger().transact(
                lambda s: L.attempt(s, aid)["receipt"].update(
                    phase="launched", pid=proc.pid, log=str(log.relative_to(bundle.path)), launched_at=L.now()
                )
            )
            try:
                proc.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                with_group(proc.pid, signal.SIGKILL)
                proc.wait()
                # A timeout says nothing about side effects already performed (REQ-MOMO-008.e).
                _interrupt(bundle, aid, f"command adapter timed out after {timeout}s; outcome unknown")
                return "interrupted"
        return "done"

    def probe(self, att: dict) -> str:
        r = att.get("receipt") or {}
        return "running" if _alive(r.get("pid")) else "unknown"


def with_group(pid: int, sig: int) -> None:
    try:
        os.killpg(os.getpgid(pid), sig)
    except (ProcessLookupError, PermissionError):
        pass


def process_fingerprint(pid: int | None) -> dict | None:
    """Identity of a live local process: its process group and start time (``ps -o lstart``,
    available on macOS and Linux). ``None`` when it cannot be read."""
    if not pid:
        return None
    try:
        pgid = os.getpgid(pid)
        p = subprocess.run(
            ["ps", "-o", "lstart=", "-p", str(pid)], capture_output=True, text=True, timeout=10
        )
    except (ProcessLookupError, PermissionError, OSError, subprocess.TimeoutExpired):
        return None
    started = p.stdout.strip()
    if p.returncode != 0 or not started:
        return None
    return {"pgid": pgid, "started": started}


def verify_owned_process(r: dict) -> tuple[bool | None, str]:
    """Whether a receipt's pid is still the process this host launched (F2/F3).

    Returns ``(True, "verified")`` only for a receipt recorded on this host whose pid is alive,
    leads its own process group and has the recorded start time. ``(False, reason)`` means the
    launched process is known to have exited; ``(None, reason)`` means it cannot be verified
    (foreign host, no fingerprint, reused pid, unreadable) and must not be signalled.
    """
    host = (r.get("identity") or {}).get("host")
    if not host:
        return None, "receipt records no host"
    if host != platform.node():
        return None, f"receipt recorded on another host ({host})"
    pid, fp = r.get("pid"), r.get("process")
    if not pid:
        return None, "receipt records no pid"
    if not fp:
        return None, "receipt records no process fingerprint"
    if not _alive(pid):
        return False, "launched process has exited"
    now = process_fingerprint(pid)
    if now is None:
        return None, "process fingerprint unreadable"
    if now != fp or fp.get("pgid") != pid:
        return None, "pid now belongs to a different process (fingerprint mismatch)"
    return True, "verified"


class AcpxAdapter(Adapter):
    """Background acpx dispatch, one fresh named session per attempt (REQ-MOMO-008.d, .e).

    The session name comes from :func:`sessions.session_identity` (bundle uid + location +
    group + role + generation), never from a sanitized attempt ID alone. After creation the
    adapter records the native IDs acpx reports, validates any requested model/config against
    what the session advertises and re-reads it to confirm acknowledgement before prompting.
    """

    name = "acpx"
    PERMISSION = {
        "approve-all": "--approve-all",
        "approve-reads": "--approve-reads",
        "deny-all": "--deny-all",
    }

    def __init__(self, cfg: dict | None, exe: str = "acpx", provenance: str | None = None):
        self.cfg = {"agent": "claude", "timeout": 1800, "permission": "approve-all", **(cfg or {})}
        self.exe = exe
        self.provenance = provenance

    def version(self) -> str:
        path = shutil.which(self.exe)
        if not path:
            raise MomoError(
                "adapter-unavailable",
                "acpx is not installed. Install it with `npm install -g acpx` (Node.js required), "
                "or choose `--adapter current` / `command`.",
            )
        p = subprocess.run([path, "--version"], capture_output=True, text=True, timeout=30)
        if p.returncode != 0:
            raise MomoError("adapter-unavailable", f"`acpx --version` failed: {p.stderr.strip()}")
        return p.stdout.strip()

    def preflight(self) -> None:
        self.version()

    def _base(self, cwd: str) -> list[str]:
        return [shutil.which(self.exe) or self.exe, "--cwd", cwd]

    def _group_probe(self, bundle, sp: dict, aid: str, role, cwd: str, agent: str) -> tuple[bool, int | None]:
        """For a group policy: is the group's current session lost, replaced or (after a bundle
        relocation) no longer the expected name; and what usage acpx reports (None = unknown)."""
        if sp["policy"] == S.POLICY_FRESH:
            return False, None
        st = bundle.ledger().read()
        rec = (st.get("sessions") or {}).get(S.session_key(sp, role))
        if rec is None or not rec.get("session_name"):
            return False, None
        expected = S.session_identity(
            {"plan_id": st.get("plan_id"), "identity": dict(st.get("identity") or {})},
            {"id": aid, "run": "", "node": ""},
            str(bundle.path),
            role=role,
            group=f"group:{sp['group']}",
            generation=rec["generation"],
            policy=sp["policy"],
        )["session_name"]
        if expected != rec["session_name"]:
            return True, None  # relocated: the recorded session belongs to another location
        show = self._show(cwd, agent, rec["session_name"])
        lost = show is None or bool(
            rec.get("acp_session_id") and show.get("acpSessionId") != rec["acp_session_id"]
        )
        return lost, S.usage_tokens(show)

    def _show(self, cwd: str, agent: str, session: str) -> dict | None:
        """``acpx sessions show --format json``; ``None`` when acpx cannot report the session."""
        try:
            p = subprocess.run(
                [*self._base(cwd), "--format", "json", agent, "sessions", "show", session],
                capture_output=True,
                text=True,
                timeout=60,
            )
        except (OSError, subprocess.TimeoutExpired):
            return None
        if p.returncode != 0:
            return None
        try:
            doc = json.loads(p.stdout)
        except json.JSONDecodeError:
            return None
        return doc if isinstance(doc, dict) and doc.get("name") in (None, session) else None

    def effective_policy(self) -> dict:
        return {
            "agent": self.cfg["agent"],
            "permission": self.cfg["permission"],
            "timeout": self.cfg["timeout"],
            "model": self.cfg.get("model"),
            "config": dict(self.cfg.get("config") or {}),
            "session_policy": S.POLICY_FRESH,
            "config_source": self.provenance,
        }

    def dispatch(self, bundle, claimed: dict) -> str:
        version = self.version()
        packet = claimed["packet"]
        aid = claimed["attempt"]
        cwd = packet["working_dir"]
        agent = self.cfg["agent"]
        role = (packet.get("role") or {}).get("path")
        adir = Path(claimed["packet_path"]).parent
        prompt = adir / "prompt.txt"
        log = adir / "adapter.log"
        policy = self.effective_policy()
        sp = S.effective_policy(packet.get("session"), packet["run_kind"], bool(packet.get("independent")))
        policy["session_policy"] = sp["policy"]
        digest = packet["definition_digest"]
        lost, usage = self._group_probe(bundle, sp, aid, role, cwd, agent)
        text = render_prompt(claimed)
        handoff_ref = None
        pre = S.plan_session(bundle.ledger().read(), {"id": aid}, sp, role, digest, lost, usage)
        if pre["action"] == "rotate":
            st = bundle.ledger().read()
            ho = S.build_handoff(bundle, st, st["sessions"][pre["key"]], digest, pre["reason"])
            if ho["problems"]:
                return self._known_failure(
                    packet,
                    "session handoff did not verify: " + "; ".join(ho["problems"]),
                    "session-handoff-unverified",
                )
            handoff_ref = bundle.ledger().put_blob("handoffs", ho)
            (adir / "handoff.json").write_text(json.dumps(ho, indent=1), encoding="utf-8")
            text += (
                f"This is session generation {pre['generation']} of a bounded group ({pre['reason']}). "
                f"Do not rely on earlier conversation; read the runner-built handoff at: {adir / 'handoff.json'}\n"
            )
        prompt.write_text(text, encoding="utf-8")

        def intent(s):
            att = L.attempt(s, aid)
            plan = S.plan_session(s, att, sp, role, digest, lost, usage)  # re-planned under the lock
            if plan["action"] == "fresh":
                ident = S.session_identity(s, att, str(bundle.path), role=role)
            else:
                ident = S.session_identity(
                    s,
                    att,
                    str(bundle.path),
                    role=role,
                    group=f"group:{sp['group']}",
                    generation=plan["generation"],
                    policy=sp["policy"],
                )
            S.commit_session(s, att, plan, digest, handoff_ref)
            ident["session_plan"] = {
                k: plan.get(k) for k in ("action", "reason", "generation", "key", "problem")
            }
            L.set_receipt(
                s,
                aid,
                {
                    "adapter": "acpx",
                    "phase": "launching",
                    "agent": agent,
                    "session": ident["session_name"],
                    "identity": ident,
                    "effective": policy,
                    "cwd": cwd,
                    "acpx_version": version,
                    "log": str(log.relative_to(bundle.path)),
                },
            )
            return ident

        # Intent first: a crash after this line but before the pid is recorded is ambiguous.
        _, ident = bundle.ledger().transact(intent)
        session = ident["session_name"]
        plan = ident["session_plan"]
        if plan["action"] == "refuse":  # serialized / unreconciled group: nothing was prompted
            return self._known_failure(packet, plan["problem"]["message"], plan["problem"]["code"])
        new = (
            subprocess.CompletedProcess([], 0, "", "")
            if plan["action"] == "reuse"
            else subprocess.run(
                [*self._base(cwd), agent, "sessions", "new", "-s", session],
                capture_output=True,
                text=True,
                timeout=120,
            )
        )
        if new.returncode != 0:
            log.write_text(new.stdout + new.stderr)
            # Nothing was prompted yet: a known failure, safe to report as a failed result.
            return self._known_failure(
                packet, f"acpx could not create session: {new.stderr.strip()[-300:]}", "session-create-failed"
            )
        show = self._show(cwd, agent, session)
        native = S.native_view(show)
        sets, problem = S.plan_selection(show, self.cfg.get("model"), self.cfg.get("config"))
        selection: dict = {"requested_model": self.cfg.get("model"), "options": {}}
        if not problem and sets:
            for oid, value in sets:
                p = subprocess.run(
                    [*self._base(cwd), agent, "set", "-s", session, oid, str(value)],
                    capture_output=True,
                    text=True,
                    timeout=60,
                )
                if p.returncode != 0:
                    problem = {
                        "code": "selection-rejected",
                        "message": f"acpx refused {oid}={value!r}: {(p.stderr or p.stdout).strip()[-200:]}",
                    }
                    break
            if not problem:
                show = self._show(cwd, agent, session)
                native = S.native_view(show)
                selection["options"] = S.acknowledged(show, sets)
                missing = [k for k, v in selection["options"].items() if not v["acknowledged"]]
                if missing:
                    problem = {
                        "code": "selection-unacknowledged",
                        "message": f"the agent did not acknowledge {missing}; refusing to prompt "
                        "with an unconfirmed model/config",
                    }
        selection["effective_model"] = native.get("current_model_id")
        selection["acknowledged"] = not problem and bool(sets)
        if problem:
            selection["problem"] = problem
        bundle.ledger().transact(
            lambda s: (
                L.attempt(s, aid)["receipt"].update(native=native, selection=selection, phase="selected"),
                S.note_session(s, plan, session, native.get("acp_session_id")),
            )
        )
        if problem:
            with contextlib.suppress(OSError, subprocess.TimeoutExpired):
                subprocess.run(
                    [*self._base(cwd), agent, "sessions", "close", session],
                    capture_output=True,
                    text=True,
                    timeout=60,
                )
            return self._known_failure(packet, problem["message"], problem["code"])
        argv = [
            *self._base(cwd),
            "--format",
            "json",
            self.PERMISSION[self.cfg["permission"]],
            "--non-interactive-permissions",
            "deny",
            "--timeout",
            str(self.cfg["timeout"]),
            agent,
            "prompt",
            "-s",
            session,
            "-f",
            str(prompt),
        ]
        fh = open(log, "ab")  # noqa: SIM115 - owned by the detached child
        proc = subprocess.Popen(argv, cwd=cwd, stdout=fh, stderr=subprocess.STDOUT, start_new_session=True)
        fh.close()
        bundle.ledger().transact(
            lambda s: L.attempt(s, aid)["receipt"].update(
                phase="launched",
                pid=proc.pid,
                process=process_fingerprint(proc.pid),
                launched_at=L.now(),
                deadline=time.time() + self.cfg["timeout"],
            )
        )
        return "background"

    @staticmethod
    def _known_failure(packet: dict, summary: str, reason: str) -> str:
        L.atomic_write(
            Path(packet["result_path"]),
            json.dumps(
                {"status": "failed", "summary": summary, "outputs": {"reason": reason}, "artifacts": []}
            ).encode(),
        )
        return "done"

    def probe(self, att: dict) -> str:
        r = att.get("receipt") or {}
        if r.get("adapter") != "acpx":
            return "unknown"
        ok, _ = verify_owned_process(r)
        return "running" if ok else "unknown"  # unverifiable pids prove nothing here

    def _target(self, r: dict) -> tuple[str, dict | None]:
        """Whether the recorded session is still the one acpx would address by name:
        ``verified`` | ``unverified`` (no recorded native ID) | ``replaced`` | ``missing``."""
        if not (r.get("session") and r.get("cwd") and shutil.which(self.exe)):
            return "missing", None
        show = self._show(r["cwd"], r.get("agent") or self.cfg["agent"], r["session"])
        if show is None:
            return "missing", None
        recorded = (r.get("native") or {}).get("acp_session_id")
        if not recorded:
            return "unverified", show
        return ("verified" if show.get("acpSessionId") == recorded else "replaced"), show

    def status(self, bundle, att: dict) -> dict:
        r = att.get("receipt") or {}
        out = {
            "attempt": att["id"],
            "state": att["state"],
            "receipt": r,
            "identity": r.get("identity"),
            "result_present": (L.attempt_dir(bundle.path, att["id"]) / "result.json").is_file(),
        }
        alive, why = verify_owned_process(r)
        out["process_alive"] = alive  # None when it cannot be verified (F3)
        out["process_check"] = why
        if r.get("deadline"):
            out["overdue"] = time.time() > r["deadline"]
        target, show = self._target(r)
        out["session_target"] = target
        out["native_now"] = S.native_view(show)
        if target in ("verified", "unverified"):
            p = subprocess.run(
                [*self._base(r["cwd"]), r["agent"], "status", "-s", r["session"]],
                capture_output=True,
                text=True,
                timeout=60,
            )
            out["acpx_status"] = (p.stdout or p.stderr).strip()[-1000:]
        return out

    def cancel(self, bundle, att: dict, actor: str) -> dict:
        r = att.get("receipt") or {}
        if att["state"] != "running":
            raise MomoError("not-running", f"{att['id']} is {att['state']}")
        target, _ = self._target(r)
        if target in ("verified", "unverified"):
            subprocess.run(
                [*self._base(r["cwd"]), r["agent"], "cancel", "-s", r["session"]],
                capture_output=True,
                text=True,
                timeout=60,
            )
        # F2: signal only a verified local process group; re-verified immediately before signalling
        ok, why = verify_owned_process(r)
        signalled = False
        if ok:
            try:
                os.killpg(r["process"]["pgid"], signal.SIGTERM)
                signalled = True
            except (ProcessLookupError, PermissionError):
                why = "process exited before it could be signalled"
        note = "" if target in ("verified", "unverified") else f"; acpx session {target}, not addressed"
        sig = "" if signalled else f"; process not signalled: {why}"
        _interrupt(bundle, att["id"], f"cancelled by {actor}; side effects so far are unknown{note}{sig}")
        return {
            "attempt": att["id"],
            "cancelled": True,
            "session_target": target,
            "signalled": signalled,
            "signal_reason": why,
        }


def extended_adapters(cfg_values: dict, provenance: dict | None = None) -> dict[str, Adapter]:
    prov = provenance or {}
    return {
        "command": CommandAdapter(cfg_values.get("command_adapter")),
        "acpx": AcpxAdapter(cfg_values.get("acpx"), provenance=prov.get("acpx")),
    }


# ------------------------------------------------------------ agent controller


def agent_controller(cfg_values: dict):
    """A controller that asks a fresh harness session (via the command adapter) for a decision.

    The returned decision is still verified by the runner; a missing or malformed decision
    becomes ``block`` so a human looks at it — never a silent accept.
    """
    cmd = CommandAdapter(cfg_values.get("command_adapter"))
    cmd.preflight()

    def controller(ctx, aid: str) -> dict:
        att = ctx.state["attempts"][aid]
        adir = L.attempt_dir(ctx.bundle.path, aid)
        packet = ctx.bundle.ledger().get_blob(att["packet"])
        cpacket = {
            "schema": "momotron-controller-packet/1",
            "attempt": aid,
            "node": packet["node"],
            "role": (skill_root() / "agents" / "controller.md").read_text(),
            "worker_result": ctx.bundle.ledger().get_blob(att["result"]),
            "checks": att.get("checks", []),
            "decision_path": str(adir / "decision.json"),
            "decision_schema": {
                "decision": "accept|retry|block|fail|choose:<outcome>",
                "reason": "string",
                "evidence": ["string"],
            },
        }
        cpath = adir / "controller-packet.json"
        cpath.write_text(json.dumps(cpacket, indent=1))
        ccfg = cmd.cfg or {}
        argv = _subst(
            ccfg["argv"],
            {
                "{packet}": str(cpath),
                "{result}": str(adir / "decision.json"),
                "{cwd}": str(ctx.bundle.path),
                "{artifacts}": str(adir),
            },
        )
        try:
            subprocess.run(argv, cwd=ctx.bundle.path, capture_output=True, timeout=ccfg.get("timeout", 3600))
            return json.loads((adir / "decision.json").read_text())
        except (OSError, subprocess.TimeoutExpired, json.JSONDecodeError, FileNotFoundError):
            return {"decision": "block", "reason": "agent controller produced no valid decision"}

    controller.__name__ = "agent-controller"
    return controller
