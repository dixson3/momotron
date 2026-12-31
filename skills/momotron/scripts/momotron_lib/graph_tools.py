# Copyright (c) 2026 James Dixson (dixson3). MIT License.
"""Tool and agent steps of graph-runtime processes (momotron-graph-runtime: ``tools``).

A process task (in a process mounted into a run store by ``graph_layout``) declares who does it:

* ``{:kind :tool :tool "<id>" :args {...} :limits {...}}`` — a tool from Momotron's **bundled
  registry** (``skills/momotron/tools/registry.json``): a PEP 723 script, its version, declared
  typed arguments, ``argv`` template, mode (``read-only`` or ``write``), accepted output shape and
  limits (timeout, output bytes). A task's ``:limits`` may only lower the registry's.
* ``{:kind :agent :role "agents/x.md"}`` or ``{:kind :agent :instructions "…"}`` — an agent step.
  Momotron builds an attempt-scoped packet (the pinned role's text and digest or the
  instructions, parameters, the accepted output shape ``:accepts``) and validates the returned
  result. Dispatching to a real agent session is the execute item.
* ``:checks [{:name … :tool "<read-only id>" :args {...}}]`` — read-only registry tools run after a
  successful step; any failure fails the attempt.

Pim owns the occurrence: Momotron claims it, runs the step and submits with **attempt identity**
(``run complete|fail --attempt ID --result-sha256 D``, ADR 0020). Pim acknowledges an identical
replay without writing and refuses a stale, unknown or conflicting submission; those refusals
surface as ``pim-stale-attempt``, ``pim-unknown-attempt``, ``pim-result-conflict`` and
``pim-result-digest-mismatch``. Nothing reaches pim before the tool id, its arguments and its
pinned digest are verified, so an unknown tool or a refused digest never advances anything.

Tools run as ``uv run --no-project --offline --script <pinned copy> <argv>`` (no shell) with the
workspace as cwd; ``path`` arguments are validated to stay inside the workspace and are passed
relative, so results are deterministic. The registry entry and script digests are pinned into
``runs/<id>/inputs/tools/`` at run start; a bundled tool that no longer matches is refused.

Write tools get a stable **operation key** (run, store, process run, element, tool, arguments —
not the attempt) and an inspectable postcondition (the script's ``--check``): the postcondition is
checked first, and when it already holds the edit is not repeated; the attempt records
``already-applied`` with the same outputs, hence the same result digest, so a retry after a lost
acknowledgement is acknowledged by pim as a replay.

Evidence lives in ``runs/<id>/attempts/<attempt-id>/``: ``packet.json``, ``attempt.json``
(argv, exit statuses, limits, durations, postcondition, path digests, result digest),
``stdout.txt``/``stderr.txt`` and ``ack.json``.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import shutil
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from . import graph_secrets as secrets
from . import ledger as L
from . import okf_dispatch, okf_sync, skill_root
from . import pim_backend as PB
from .errors import MomoError

if TYPE_CHECKING:
    from .graph_planning import Planner

REGISTRY_DIR = skill_root() / "tools"
REGISTRY_FILE = "registry.json"
REGISTRY_SCHEMA = "momotron-tool-registry/1"
PACKET_SCHEMA = "momotron-graph-packet/1"
ATTEMPT_SCHEMA = "momotron-graph-attempt/1"
MODES = ("read-only", "write")
TYPES: dict[str, Any] = {
    "string": str,
    "integer": int,
    "number": (int, float),
    "boolean": bool,
    "array": list,
    "object": dict,
}
ARG_TYPES = ("path", "string", "integer", "boolean")

# --------------------------------------------------------------------------- helpers


def canonical(obj: Any) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


def sha256_bytes(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def sha256_file(path: Path) -> str:
    return sha256_bytes(Path(path).read_bytes())


def _write_json(path: Path, doc: Any) -> None:
    L.atomic_write(path, (json.dumps(doc, indent=1, sort_keys=True) + "\n").encode())


def _type_ok(value: Any, typ: str) -> bool:
    py = TYPES.get(typ)
    if py is None:
        return False
    if isinstance(value, bool) and typ in ("integer", "number"):
        return False
    return isinstance(value, py)


def check_shape(values: Any, shape: dict, where: str) -> list[str]:
    """Problems of ``values`` against an accepted output shape ``{name: {type, required}}``:
    an object, no undeclared keys, every required key, every value of its declared type."""
    if not isinstance(values, dict):
        return [f"{where}: expected an object, got {type(values).__name__}"]
    problems = [f"{where}.{k}: undeclared output" for k in sorted(values) if k not in shape]
    for k, spec in sorted(shape.items()):
        if k not in values:
            if spec.get("required"):
                problems.append(f"{where}.{k}: required output missing")
        elif not _type_ok(values[k], spec.get("type", "")):
            problems.append(f"{where}.{k}: expected {spec.get('type')}, got {type(values[k]).__name__}")
    return problems


# --------------------------------------------------------------------------- registry


def load_registry(root: Path = REGISTRY_DIR) -> dict[str, dict]:
    """The bundled registry's tools, validated structurally."""
    f = Path(root) / REGISTRY_FILE
    try:
        doc = json.loads(f.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise MomoError("tool-registry-invalid", f"{f}: unreadable registry") from exc
    if doc.get("schema") != REGISTRY_SCHEMA:
        raise MomoError("tool-registry-invalid", f"{f}: unknown schema {doc.get('schema')!r}")
    tools = doc.get("tools") or {}
    for tid, spec in tools.items():
        bad = [k for k in ("version", "script", "mode", "args", "argv", "outputs", "limits") if k not in spec]
        if bad or spec["mode"] not in MODES or not (Path(root) / spec["script"]).is_file():
            raise MomoError(
                "tool-registry-invalid", f"{f}: tool {tid!r} is incomplete ({bad or spec['mode']})"
            )
        if spec["mode"] == "write" and not spec.get("postcondition"):
            raise MomoError("tool-registry-invalid", f"{f}: write tool {tid!r} declares no postcondition")
        for a in spec["args"].values():
            if a.get("type") not in ARG_TYPES:
                raise MomoError("tool-registry-invalid", f"{f}: tool {tid!r} has an argument of unknown type")
    return tools


def spec_digest(spec: dict) -> str:
    return sha256_bytes(canonical(spec))


def pin_tools(inputs: Path, root: Path = REGISTRY_DIR) -> dict:
    """Copy the bundled registry and every tool script into ``inputs/tools/``; return the digests
    (called by ``graph_layout.start``)."""
    tools = load_registry(root)
    dest = Path(inputs) / "tools"
    dest.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(Path(root) / REGISTRY_FILE, dest / REGISTRY_FILE)
    pinned = {}
    for tid, spec in sorted(tools.items()):
        target = dest / spec["script"]
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(Path(root) / spec["script"], target)
        if tid == "okf-sync-stage":
            shutil.copyfile(Path(root) / "okf_adapter.py.lock", target.with_suffix(".py.lock"))
        pinned[tid] = {
            "version": spec["version"],
            "mode": spec["mode"],
            "script": spec["script"],
            "script_sha256": sha256_file(target),
            "spec_sha256": spec_digest(spec),
        }
    from . import okf_pins

    return {
        "registry_sha256": sha256_file(dest / REGISTRY_FILE),
        "tools": pinned,
        "okf": okf_pins.pin(inputs),
    }


# --------------------------------------------------------------------------- steps


@dataclass
class ProcRun:
    """A run of a mounted process (``<pid>#<alias>``) in the run store."""

    pid: str
    run: str
    namespace: str


@dataclass
class ToolCall:
    tool: str
    spec: dict
    args: dict  # validated, path arguments workspace-relative
    script: Path  # the pinned, verified copy
    script_sha256: str
    limits: dict
    name: str = ""


@dataclass
class Step:
    pr: ProcRun
    occurrence: str
    element: str
    kind: str  # tool | agent
    props: dict
    call: ToolCall | None = None
    checks: list[ToolCall] = field(default_factory=list)


@dataclass
class Outcome:
    kind: str  # complete | fail
    outputs: dict | None = None
    result: Any = None
    reason: str | None = None
    evidence: dict = field(default_factory=dict)

    @property
    def digest(self) -> str:
        if self.kind == "complete":
            return _pim().result_digest("complete", self.outputs or {}, self.result)
        return _pim().result_digest("fail", reason=self.reason)


def scan_outcome(oc: Outcome) -> Outcome:
    """Redact the final outcome and its evidence before computing the persisted digest."""
    payload, findings = secrets.scan_value({"outputs": oc.outputs, "result": oc.result, "reason": oc.reason})
    oc.outputs, oc.result, oc.reason = payload["outputs"], payload["result"], payload["reason"]
    oc.evidence, evidence_findings = secrets.scan_value(oc.evidence)
    findings.extend(evidence_findings)
    oc.evidence["result_sha256"] = oc.digest
    oc.evidence["redactions"] = findings
    return oc


def persist_agent(adir: Path, oc: Outcome) -> None:
    """Keep findings when accepting a reply that was rewritten by an earlier attempt."""
    attempt_file = adir / "attempt.json"
    try:
        prior = json.loads(attempt_file.read_bytes())
    except FileNotFoundError:
        prior = {}
    except ValueError:
        raise MomoError("attempt-invalid", "the attempt record is invalid") from None
    if prior.get("submitted") == oc.evidence["submitted"]:
        for finding in prior.get("redactions", []):
            if finding not in oc.evidence["redactions"]:
                oc.evidence["redactions"].append(finding)
    # Preserve the writer's timestamps unless ingress redacted the reply.
    preserve = False
    if (adir / "native-worker").exists() or (adir / "worker-completion.json").exists():
        try:
            preserve = json.loads((adir / "result.json").read_bytes()) == oc.evidence["submitted"]
        except (OSError, ValueError) as exc:
            raise MomoError("attempt-invalid", "cannot verify the supervised worker result") from exc
    _write_json(attempt_file, oc.evidence)
    if not preserve:
        _write_json(adir / "result.json", oc.evidence["submitted"])


def _pim() -> Any:
    return PB.binding()


def attempt_error(e: Exception, op: str) -> MomoError:
    """A pim refusal of an attempt-identified submission, with its contract code named."""
    err = PB.pim_error(e, op)
    code = err.detail["pim"].get("contract_code")
    if code:
        err.code = "pim-" + code.replace("_", "-")
    return err


class Dispatcher:
    """Claims, runs and submits process steps of one graph run.

    ``store`` is an open ``pim.Pim`` handle on the run store (``graph_layout.open_store``);
    ``workspace`` is the directory tools work in (a target checkout); ``params`` binds
    ``{param:NAME}`` in task arguments and is copied into agent packets.
    """

    planner: Planner
    sync_owner: str | None
    observer_deadline: float | None = None
    observer_control: dict | None = None
    effect_attempt: str | None = None
    effect_marker: Path | None = None

    def __init__(
        self,
        run: Any,
        pim: Any,
        store: Any,
        *,
        workspace: Path,
        claimant: str = "momotron-worker",
        params: dict | None = None,
        registry_root: Path = REGISTRY_DIR,
        handles: dict | None = None,
    ):
        self.run, self.pim, self.store = run, pim, store
        from .observer_control import capture_generation

        self.control_generation = capture_generation(run, read_only=True)
        self.raw_workspace = workspace
        self.sync_context: dict[str, str | int] | None = None
        self.sync_inputs = None
        self.workspace = Path(workspace).resolve()
        if not self.workspace.is_dir():
            raise MomoError("workspace-missing", f"tool workspace {self.workspace} is not a directory")
        self.claimant = claimant
        self.params = dict(params or {})
        self.registry_root = Path(registry_root)
        mf = run.inputs_dir / "manifest.json"
        if sha256_file(mf) != run.meta.get("inputs_manifest_sha256"):
            raise MomoError("inputs-tampered", f"{mf} no longer matches the digest recorded in run.json")
        try:
            self.manifest = json.loads(mf.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise MomoError("inputs-tampered", f"{mf}: unreadable manifest") from exc
        if "okf" in self.manifest.get("bundled_tools", {}):
            from . import okf_pins

            okf_pins.verify(run.inputs_dir.parent)
        # One pim handle per namespace, shareable between dispatchers (`handles`): every write
        # names its actor with `by=`, and each open handle holds memory in the store owner, so
        # many handles on one store exhaust its buffer pool.
        self._handles: dict[str, Any] = {} if handles is None else handles

    # -- pim access --------------------------------------------------------------------

    def _h(self, namespace: str) -> Any:
        if namespace not in self._handles:
            self._handles[namespace] = self._call(
                "open",
                PB.store_handle,
                self.pim,
                self.store.store_uri,
                namespace,
                actor="momotron",
                cwd=self.run.plan.state_base,
                source=self.store,
            )
        return self._handles[namespace]

    def _call(self, op: str, fn, *args, **kwargs) -> dict:
        planner = getattr(self, "planner", None)
        if check := getattr(planner, "check_effect", None):
            check(self.run)
        try:
            return fn(*args, **kwargs)
        except self.pim.PimError as e:
            raise attempt_error(e, op) from None

    def start_process(self, pid: str) -> ProcRun:
        """Start a run of the process mounted as ``pid`` (plain ``run start``; invocation
        bindings belong to later items)."""
        entry = (self.manifest.get("processes") or {}).get(pid)
        if not entry:
            raise MomoError("process-not-pinned", f"run {self.run.run_id} pinned no process {pid!r}")
        if pid == "plan-observer" and self.observer_deadline is None:
            raise MomoError("process-forbidden", "plan-observer requires a disposable probe store")
        ns = entry["namespace"]
        h = self._h(ns)
        procs = [
            n
            for n in self._call("node-list", h.node_list)["nodes"]
            if n.get("kind") == "process"
            and any(lb.startswith(f"pim-mount:{pid}@") for lb in n.get("labels", []))
        ]
        if len(procs) != 1:
            raise MomoError("process-not-pinned", f"mount {pid!r} holds {len(procs)} process nodes, not one")
        alias = next(lb.split(":", 1)[1] for lb in procs[0]["labels"] if lb.startswith("pim-alias:"))
        r = self._call("run-start", h.run, "run", {"op": "start", "target": alias}, by=self.claimant)
        return ProcRun(pid, r["run"], ns)

    def show(self, pr: ProcRun) -> dict:
        return self._call("run-show", self._h(pr.namespace).run, "run", {"op": "show", "target": pr.run})

    def actionable(self, pr: ProcRun) -> list[dict]:
        return self._call("run-ready", self._h(pr.namespace).run, "run", {"op": "ready", "target": pr.run})[
            "actionable"
        ]

    def occurrence(self, pr: ProcRun, occurrence: str) -> dict:
        for o in self.show(pr)["occurrences"]:
            if o["occurrence"] == occurrence:
                return o
        raise MomoError("unknown-occurrence", f"run {pr.run} has no occurrence {occurrence}")

    def row(self, pr: ProcRun, occurrence: str) -> dict:
        """A resolvable row for any occurrence, including a claimed (running) one that is no longer
        actionable — what a restarted controller needs to resume an attempt."""
        occ = self.occurrence(pr, occurrence)
        label = f"pim-alias:{occ['element']}"  # a mounted element's alias is <mount>#<process>/<el>
        for n in self._call("node-list", self._h(pr.namespace).node_list)["nodes"]:
            if label in (n.get("labels") or []):
                return {"occurrence": occurrence, "element": occ["element"], "element_id": n["id"]}
        raise MomoError("unknown-occurrence", f"no element node {label!r} for occurrence {occurrence}")

    def claim(self, pr: ProcRun, occurrence: str) -> dict:
        if pr.pid == "okf-sync":
            row = self.row(pr, occurrence)
            if row["element"] in {"okf-sync#sync/scope", "okf-sync#sync/stage", "okf-sync#sync/finish"}:
                self.resolve(pr, row)
        return self._call(
            "run-claim",
            self._h(pr.namespace).run,
            "run",
            {"op": "claim", "target": occurrence},
            by=self.claimant,
        )

    def attempt_dir(self, attempt: str) -> Path:
        return self.run.path / "attempts" / attempt

    # -- resolution (before anything is claimed or executed) ------------------------------

    def resolve(self, pr: ProcRun, row: dict) -> Step:
        """Resolve an actionable task row: its executor, tool, validated arguments, limits and
        checks. Raises (``tool-unknown``, ``tool-digest-mismatch``, ``tool-args-invalid``, …)
        before any claim or execution."""
        node = self._call("node-show", self._h(pr.namespace).node_show, {"id": row["element_id"]})["node"]
        props = node.get("props") or {}
        ex = props.get("executor") or {}
        kind = ex.get("kind") if isinstance(ex, dict) else None
        if not isinstance(kind, str) or not kind:  # validated before the step exists or is claimed
            raise MomoError(
                "executor-invalid",
                f"{row['element']}: the executor needs a kind (tool or agent), got {kind!r}",
            )
        if kind not in ("tool", "agent"):
            raise MomoError(
                "executor-unsupported", f"{row['element']}: executor kind {kind!r} is not tool or agent"
            )
        step = Step(pr, row["occurrence"], row["element"], kind, props)
        if kind == "tool":
            args = ex.get("args") or {}
            if pr.pid == "okf-sync":
                from . import okf_review as R

                R.check(R.TOOLS.get(row["element"]) == ex.get("tool") and not props.get("checks"))
                args = R.expand(self, pr, row["element"], args)
            step.call = self._tool_call(ex.get("tool"), args, ex.get("limits"), row["element"], pr.pid)
        for i, chk in enumerate(props.get("checks") or []):
            if not isinstance(chk, dict) or "tool" not in chk:
                raise MomoError("check-invalid", f"{row['element']}: check {i + 1} must name a registry tool")
            if str(chk["tool"]).startswith("okf-sync-"):
                raise MomoError("tool-forbidden", "OKF sync cannot be used as a check")
            call = self._tool_call(
                chk["tool"], chk.get("args") or {}, chk.get("limits"), row["element"], pr.pid
            )
            if call.spec["mode"] != "read-only":
                raise MomoError(
                    "check-invalid", f"{row['element']}: check tool {chk['tool']!r} is not read-only"
                )
            call.name = chk.get("name") or f"check-{i + 1}"
            step.checks.append(call)
        if step.call and step.call.tool == "okf-sync-scope":
            from . import okf_review

            okf_review.identity(self, pr)
            okf_sync.checked_scope(self, pr, step.call.args)
        elif pr.pid == "okf-sync" and step.element == "okf-sync#sync/compare":
            okf_sync.checked_scope(self, pr, self.params, initial=False)
        if step.call and step.call.tool.startswith("okf-sync-"):
            from . import okf_review as R

            R.guard(self, step, issue=True)
        return step

    def _tool_call(
        self, tid: Any, raw_args: dict, limits: dict | None, where: str, pid: str | None = None
    ) -> ToolCall:
        if (
            isinstance(tid, str)
            and tid.startswith("observer-")
            and (
                self.observer_deadline is None
                or pid != "plan-observer"
                or where != "plan-observer#probe/" + tid.removeprefix("observer-")
            )
        ):
            raise MomoError("tool-forbidden", "observer tools require the disposable observer process")
        if (
            isinstance(tid, str)
            and tid.startswith("okf-sync-")
            and (pid != "okf-sync" or where != "okf-sync#sync/" + tid.removeprefix("okf-sync-"))
        ):
            raise MomoError("tool-forbidden", "OKF sync tools require the bundled okf-sync process")
        bundled = load_registry(self.registry_root)
        if not isinstance(tid, str) or tid not in bundled:
            raise MomoError("tool-unknown", f"{where}: no bundled tool {tid!r}", known=sorted(bundled))
        pinned = ((self.manifest.get("bundled_tools") or {}).get("tools") or {}).get(tid)
        if not pinned:
            raise MomoError(
                "tool-not-pinned", f"{where}: tool {tid!r} was not pinned when run {self.run.run_id} started"
            )
        if tid in okf_dispatch.TOOLS:
            okf_dispatch.check(self.run.inputs_dir, self.manifest["bundled_tools"], tid)
        spec = bundled[tid]
        copy = self.run.inputs_dir / "tools" / pinned["script"]
        digests = {
            "spec": spec_digest(spec),
            "bundled script": sha256_file(self.registry_root / spec["script"]),
            "pinned copy": sha256_file(copy) if copy.is_file() else None,
        }
        expected = {"spec": pinned["spec_sha256"], "bundled script": pinned["script_sha256"]}
        expected["pinned copy"] = pinned["script_sha256"]
        bad = {k: {"expected": expected[k], "observed": v} for k, v in digests.items() if v != expected[k]}
        if bad:
            raise MomoError(
                "tool-digest-mismatch",
                f"{where}: tool {tid!r} does not match the digests pinned at run start ({', '.join(bad)})",
                tool=tid,
                mismatch=bad,
            )
        return ToolCall(
            tid,
            spec,
            self._bind_args(tid, spec, raw_args, where),
            copy,
            pinned["script_sha256"],
            self._limits(spec, limits),
        )

    def _bind_args(self, tid: str, spec: dict, raw: dict, where: str) -> dict:
        declared = spec["args"]
        problems = [f"{k}: undeclared argument" for k in sorted(raw) if k not in declared]
        out: dict[str, Any] = {}
        for k, a in declared.items():
            if k not in raw:
                if a.get("required"):
                    problems.append(f"{k}: required argument missing")
                continue
            v = self._expand(raw[k], where)
            t = a["type"]
            if t == "path":
                if not isinstance(v, str) or not v:
                    problems.append(f"{k}: expected a relative path")
                    continue
                if tid in okf_dispatch.TOOLS or tid.startswith("okf-sync-"):
                    out[k] = v
                    continue
                p = Path(v)
                full = (self.workspace / p).resolve()
                if p.is_absolute() or not full.is_relative_to(self.workspace):
                    problems.append(f"{k}: {v!r} is outside the workspace")
                    continue
                if a.get("must_exist") and not full.exists():
                    problems.append(f"{k}: {v!r} does not exist in the workspace")
                    continue
                out[k] = full.relative_to(self.workspace).as_posix() or "."
            elif _type_ok(v, t):
                out[k] = v
            else:
                problems.append(f"{k}: expected {t}, got {type(v).__name__}")
        if not problems and tid in okf_dispatch.TOOLS:
            try:
                okf_dispatch.validate_args(out)
            except ValueError:
                problems.append("expected a relative bundle root and UTC evaluation time")
        if not problems and tid == "okf-sync-scope":
            try:
                okf_sync.validate_params(out)
                with okf_sync.ExitStack() as stack:
                    okf_sync.workspace_fd(stack, self.raw_workspace)
            except (OSError, ValueError, TypeError):
                problems.append("invalid sync arguments or workspace")
        if problems:
            raise MomoError("tool-args-invalid", f"{where}: invalid arguments for {tid!r}", problems=problems)
        return out

    def _expand(self, v: Any, where: str) -> Any:
        if isinstance(v, str) and v.startswith("{param:") and v.endswith("}"):
            name = v[7:-1]
            if self.sync_inputs is not None and name in self.sync_inputs:
                if name in self.params:
                    raise MomoError("param-invalid", "Reserved process digest")
                return self.sync_inputs[name]
            if name not in self.params:
                raise MomoError("param-invalid", f"{where}: argument references unbound parameter {name!r}")
            return self.params[name]
        return v

    @staticmethod
    def _limits(spec: dict, task: dict | None) -> dict:
        out = dict(spec["limits"])
        for k, v in (task or {}).items():
            if k in out and isinstance(v, int) and not isinstance(v, bool) and 0 < v:
                out[k] = min(out[k], v)  # a task can only tighten the registry's limits
        return out

    # -- attempt identity ----------------------------------------------------------------

    def require_current(self, pr: ProcRun, occurrence: str, attempt: str) -> dict:
        """Refuse (before any work) an attempt that is unknown or superseded by a later one."""
        occ = self.occurrence(pr, occurrence)
        ids = [a["attempt"] for a in occ.get("attempts") or []]
        if attempt not in ids:
            raise MomoError("unknown-attempt", f"{occ['element']} has no attempt {attempt}", attempt=attempt)
        if ids[-1] != attempt:
            raise MomoError(
                "stale-attempt",
                f"attempt {attempt} of {occ['element']} was superseded by {ids[-1]}",
                attempt=attempt,
            )
        return occ

    # -- tools ---------------------------------------------------------------------------

    def operation_key(self, step: Step, call: ToolCall) -> str:
        return sha256_bytes(
            canonical(
                {
                    "run": self.run.run_id,
                    "store": self.run.meta["store"]["store_uuid"],
                    "process_run": step.pr.run,
                    "element": step.element,
                    "tool": call.tool,
                    "args": call.args,
                }
            )
        )[:32]

    def _argv(self, call: ToolCall, op_key: str | None) -> list[str]:
        subs = {**{k: str(v) for k, v in call.args.items()}, "operation_key": op_key or ""}
        out = []
        for a in call.spec["argv"]:
            for k, v in subs.items():
                a = a.replace("{" + k + "}", v)
            out.append(a)
        return out

    def _authorize_tool(self):
        """Under controller exclusion, pin the first effect and fence every subsequent launch."""
        from .supervision import require_effect

        require_effect(self.run, self.effect_attempt)
        if self.effect_marker is not None:
            self.effect_marker.touch(exist_ok=False)
            self.effect_marker = None

    def _invoke(self, call: ToolCall, argv: list[str]) -> dict:
        """Run the pinned script with structured argv and no shell, enforcing its limits."""
        if self.observer_deadline is not None:
            # A probe runs the verified stdlib script directly, with no uv grandchild or ambient secrets.
            from . import observer_recipe

            cmd = observer_recipe.command(self.workspace, call, argv)
            env = {}
        else:
            env = {k: v for k, v in os.environ.items() if k not in ("VIRTUAL_ENV", "PYTHONPATH")}
            cmd = ["uv", "run", "--no-project", "--quiet", "--offline", "--script", str(call.script), *argv]
        t0 = time.monotonic()
        PB.discard_read_view()
        from . import graph_execute as X
        from .observer_control import check_generation

        generation = getattr(getattr(self, "planner", None), "control_generation", None)
        if generation is None:
            generation = self.control_generation
        try:
            with self.effect_guard(), X._controller_lock(self.run):
                check_generation(self.run, generation)
                X._recheck(self.run)
                if self.observer_deadline is not None:
                    from .observer_watch import _current

                    if not self.observer_control or not _current(self.run, self.observer_control):
                        raise MomoError("watch-inactive", "observer lease no longer current")
                    if time.monotonic() >= self.observer_deadline:
                        raise TimeoutError("observer deadline expired before launch")
                else:
                    self._authorize_tool()
                from .observer_shutdown import launch

                proc = launch(
                    self.run,
                    "tool",
                    lambda: subprocess.Popen(
                        cmd, cwd=self.workspace, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env
                    ),
                    turn=call.script.name,
                )
            with proc:
                try:
                    if self.observer_deadline is None:
                        out, err = proc.communicate(timeout=call.limits["timeout"])
                    else:
                        from .observer_recipe import read_output

                        out, err = read_output(proc, call.limits, self.observer_deadline)
                except BaseException:
                    proc.kill()
                    proc.wait()
                    raise
            code, why = proc.returncode, None
        except subprocess.TimeoutExpired as e:
            code, out, err, why = (
                None,
                e.stdout or b"",
                e.stderr or b"",
                f"timeout after {call.limits['timeout']}s",
            )
        rec = {
            "argv": argv,
            "exit": code,
            "seconds": round(time.monotonic() - t0, 3),
            "stdout_bytes": len(out),
            "stderr_bytes": len(err),
            "stdout": out[: call.limits["max_output_bytes"]].decode("utf-8", "replace"),
            "stderr": err[-4000:].decode("utf-8", "replace"),
        }
        if why is None and len(out) > call.limits["max_output_bytes"]:
            why = f"output limit exceeded ({len(out)} > {call.limits['max_output_bytes']} bytes)"
        if why is None:
            try:
                rec["parsed"] = json.loads(out)
            except ValueError:
                why = "malformed output: stdout is not JSON"
        rec["error"] = why
        return rec

    def _outputs(
        self, call: ToolCall, rec: dict, extra: tuple[str, ...] = ()
    ) -> tuple[dict | None, str | None]:
        if rec["error"]:
            return None, f"tool {call.tool}: {rec['error']}"
        parsed = rec["parsed"]
        if isinstance(parsed, dict):
            parsed = {k: v for k, v in parsed.items() if k not in extra}
        problems = check_shape(parsed, call.spec["outputs"], "outputs")
        if problems:
            return None, f"tool {call.tool}: malformed output: {'; '.join(problems)}"
        return parsed, None

    def _run_tool(self, step: Step, call: ToolCall) -> tuple[dict | None, str | None, dict]:
        """Execute one tool call; returns (outputs, failure reason, evidence)."""
        ev: dict[str, Any] = {"tool": call.tool, "mode": call.spec["mode"], "limits": call.limits}
        if call.tool.startswith("okf-sync-") or call.tool in okf_dispatch.TOOLS:
            # Bundled calls run in process and never pass through _invoke.
            from . import graph_execute as X

            with self.effect_guard(), X._controller_lock(self.run):
                self._authorize_tool()
        if call.tool.startswith("okf-sync-"):
            from . import okf_review

            return okf_review.run_pinned(self, step, call)
        if call.tool in okf_dispatch.TOOLS:
            try:
                report = okf_dispatch.run_pinned(
                    self.run.inputs_dir, self.manifest["bundled_tools"], self.workspace, call
                )
                evidence = report.evidence
            except (ValueError, OSError, MomoError):
                evidence = {"verdict": "fail", "code": "okf-input-invalid"}
            ev["okf"] = evidence
            outputs = {key: evidence.get(key, {}) for key in ("verdict", "code", "counts")}
            why = None if evidence["verdict"] == "pass" else f"{call.tool}: {evidence['code']}"
            return (outputs if why is None else None), why, ev
        if call.spec["mode"] == "read-only":
            rec = self._invoke(call, self._argv(call, None))
            ev["runs"] = [rec]
            outputs, why = self._outputs(call, rec)
            if why is None and rec["exit"] != 0:
                why = f"tool {call.tool} exited {rec['exit']}"
            return (outputs if why is None else None), why, {**ev, "outputs": outputs}
        op = self.operation_key(step, call)
        ev["operation_key"] = op
        base = self._argv(call, op)
        check = [*base, *call.spec["postcondition"]]
        before = self._invoke(call, check)
        ev["runs"] = [before]
        pre, why = self._outputs(call, before, ("satisfied",))
        if why or before["exit"] != 0:
            return None, why or f"tool {call.tool} postcondition check exited {before['exit']}", ev
        if before["parsed"].get("satisfied") is True:
            ev.update(status="already-applied", postcondition={"before": True, "after": True})
            return pre, None, ev
        apply = self._invoke(call, base)
        ev["runs"].append(apply)
        outputs, why = self._outputs(call, apply)
        if why or apply["exit"] != 0:
            return None, why or f"tool {call.tool} exited {apply['exit']}", ev
        after = self._invoke(call, check)
        ev["runs"].append(after)
        post, why = self._outputs(call, after, ("satisfied",))
        if why or after["parsed"].get("satisfied") is not True or post != outputs:
            ev["postcondition"] = {"before": False, "after": False}
            return None, why or f"tool {call.tool}: postcondition does not hold after applying", ev
        ev.update(status="applied", postcondition={"before": False, "after": True})
        return outputs, None, ev

    def _path_digests(self, calls: list[ToolCall]) -> dict[str, str | None]:
        out: dict[str, str | None] = {}
        for c in calls:
            if c.tool in okf_dispatch.TOOLS or c.tool.startswith("okf-sync-"):
                continue
            for k, a in c.spec["args"].items():
                if a["type"] == "path" and k in c.args:
                    f = self.workspace / c.args[k]
                    out[c.args[k]] = sha256_file(f) if f.is_file() else None
        return dict(sorted(out.items()))

    effect_guard = staticmethod(contextlib.nullcontext)

    def execute(self, step: Step, attempt: str) -> Outcome:
        """Run a resolved tool step for ``attempt`` (current, or its recorded replay) and its
        checks; writes the attempt evidence; submits nothing."""
        current = self.require_current(step.pr, step.occurrence, attempt)
        call = step.call
        if call is None:
            raise MomoError("usage", f"{step.element} is an agent step; use agent_packet/submit_agent")
        if call.tool.startswith("okf-sync-"):
            from . import okf_review

            okf_review.check(
                current["status"] == "running" and current["attempts"][-1]["actor"] == self.claimant
            )
            okf_review.guard(self, step)
        adir = self.attempt_dir(attempt)
        adir.mkdir(parents=True, exist_ok=True)
        with self.effect_guard():
            _write_json(adir / "packet.json", self._tool_packet(step, attempt))
        outputs, why, ev = self._run_tool(step, call)
        checks = []
        if why is None:
            for chk in step.checks:
                with self.effect_guard():
                    self.require_current(step.pr, step.occurrence, attempt)
                o, cwhy, cev = self._run_tool(step, chk)
                checks.append({"name": chk.name, "tool": chk.tool, "ok": cwhy is None, "evidence": cev})
                if cwhy:
                    why = f"check {chk.name} failed: {cwhy}"
                    break
        result = {
            "tool": call.tool,
            "version": call.spec["version"],
            "mode": call.spec["mode"],
            "script_sha256": call.script_sha256,
            "args": call.args,
            "checks": [{"name": c["name"], "tool": c["tool"], "ok": c["ok"]} for c in checks],
        }
        if "okf" in ev:
            result["okf"] = ev["okf"]
        for entry, check in zip(result["checks"], checks, strict=True):
            if "okf" in check["evidence"]:
                entry["okf"] = check["evidence"]["okf"]
        if call.tool == "okf-sync-finish" and why is None:
            result["artifacts"] = ev["artifacts"]
        if "operation_key" in ev:
            result["operation_key"] = ev["operation_key"]
        oc = Outcome("complete", outputs, result) if why is None else Outcome("fail", reason=why)
        oc.evidence = {
            "schema": ATTEMPT_SCHEMA,
            "attempt": attempt,
            "occurrence": step.occurrence,
            "element": step.element,
            "kind": oc.kind,
            "reason": oc.reason,
            "result": result,
            "outputs": outputs,
            "tool": ev,
            "checks": checks,
            "paths": self._path_digests([call, *step.checks]),
        }
        scan_outcome(oc)
        for i, run in enumerate(oc.evidence["tool"].get("runs", []), 1):
            for stream in ("stdout", "stderr"):
                name = f"{stream}-{i}.txt"
                location = f"/tool/runs/{i - 1}/{stream}"
                oc.evidence["redactions"].extend(
                    {**finding, "location": name}
                    for finding in list(oc.evidence["redactions"])
                    if finding["location"] == location
                )
                with self.effect_guard():
                    (adir / name).write_text(run[stream], encoding="utf-8")
        with self.effect_guard():
            _write_json(adir / "attempt.json", oc.evidence)
        return oc

    def _tool_packet(self, step: Step, attempt: str) -> dict:
        call = step.call
        assert call is not None
        return {
            "schema": PACKET_SCHEMA,
            "kind": "tool",
            "run_id": self.run.run_id,
            "process_run": step.pr.run,
            "occurrence": step.occurrence,
            "element": step.element,
            "attempt": attempt,
            "tool": {
                "id": call.tool,
                "version": call.spec["version"],
                "mode": call.spec["mode"],
                "script_sha256": call.script_sha256,
                "args": call.args,
                "limits": call.limits,
                "outputs": call.spec["outputs"],
            },
            "checks": [{"name": c.name, "tool": c.tool, "args": c.args} for c in step.checks],
            "workspace": "."
            if any(
                c.tool in okf_dispatch.TOOLS or c.tool.startswith("okf-sync-") for c in [call, *step.checks]
            )
            else str(self.workspace),
        }

    # -- submission ----------------------------------------------------------------------

    def submit(self, step: Step, attempt: str, oc: Outcome) -> dict:
        """Report an outcome to pim with attempt identity and its result digest; pim's
        acknowledgement (``replayed`` for an identical repeat) is written to ``ack.json``."""
        if step.pr.pid == "okf-sync" and step.element.endswith("/compare"):
            raise MomoError("okf-foreground-only", "Use graph worker-reply for a checked proposal")
        if step.element == "okf-sync#sync/finish" and oc.kind == "complete":
            from . import graph_execute as X

            with X._controller_lock(self.run):
                return X.submit(
                    self.planner,
                    step.pr,
                    step.occurrence,
                    attempt,
                    oc,
                    self.claimant,
                    self.sync_owner,
                    step.element,
                    workspace=self.raw_workspace,
                )
        if step.pr.pid == "okf-sync" and oc.kind == "complete":
            from . import okf_review

            okf_review.verify_submit(self, step, attempt, oc)
        h = self._h(step.pr.namespace)
        if oc.kind == "complete":
            ack = self._call(
                "run-complete",
                h.run_complete,
                step.occurrence,
                attempt=attempt,
                outputs=oc.outputs or {},
                result=oc.result,
                result_sha256=oc.digest,
                by=self.claimant,
            )
        else:
            ack = self._call(
                "run-fail",
                h.run_fail,
                step.occurrence,
                attempt=attempt,
                reason=oc.reason,
                result_sha256=oc.digest,
                by=self.claimant,
            )
        rec = {"ack": ack.get("ack"), "replayed": bool(ack.get("replayed")), "kind": oc.kind}
        _write_json(self.attempt_dir(attempt) / "ack.json", rec)
        return {**rec, "result_sha256": oc.digest, "reason": oc.reason}

    def dispatch_tool(self, pr: ProcRun, row: dict) -> dict:
        """Resolve (refusing before any claim), claim, execute and submit one tool step."""
        step = self.resolve(pr, row)
        if step.kind != "tool":
            raise MomoError("usage", f"{step.element} is not a tool step")
        attempt = self.claim(pr, step.occurrence)["attempt"]
        dispatch = self.execute
        oc = dispatch(step, attempt)
        response = {"attempt": attempt, "outcome": oc.kind, **self.submit(step, attempt, oc)}
        if "okf" in oc.evidence["tool"] or any("okf" in c["evidence"] for c in oc.evidence["checks"]):
            response["tool_result"] = oc.evidence["result"]
        return response

    # -- agents --------------------------------------------------------------------------

    def agent_packet(self, step: Step, attempt: str) -> dict:
        """The attempt-scoped packet of an agent step: the pinned role (path, digest, text) or the
        inline instructions, parameters and the accepted output shape."""
        if step.pr.pid == "okf-sync":
            raise MomoError("okf-foreground-only", "Compare requires foreground context")
        self.require_current(step.pr, step.occurrence, attempt)
        ex = step.props.get("executor") or {}
        packet: dict[str, Any] = {
            "schema": PACKET_SCHEMA,
            "kind": "agent",
            "run_id": self.run.run_id,
            "process_run": step.pr.run,
            "occurrence": step.occurrence,
            "element": step.element,
            "attempt": attempt,
            "title": step.props.get("title"),
            "description": step.props.get("description"),
            "params": {"run": self.params, "task": step.props.get("params") or {}},
            "accepts": step.props.get("accepts") or {},
            "result_path": str(self.attempt_dir(attempt) / "result.json"),
            "result_shape": '{"status": "succeeded"|"failed", "summary": str, "outputs": {…accepts}}',
        }
        if ex.get("role"):
            packet["role"] = self._role(step.pr.pid, ex["role"])
        elif ex.get("instructions"):
            text = ex["instructions"]
            packet["instructions"] = {"text": text, "sha256": sha256_bytes(text.encode())}
        else:
            raise MomoError("executor-invalid", f"{step.element}: an agent step needs :role or :instructions")
        adir = self.attempt_dir(attempt)
        adir.mkdir(parents=True, exist_ok=True)
        _write_json(adir / "packet.json", packet)
        return packet

    def _role(self, pid: str, rel: str) -> dict:
        entry = self.manifest["processes"][pid]
        pinned = (entry.get("files") or {}).get(rel)
        f = self.run.inputs_dir / entry["dir"] / rel
        if pinned is None or not f.is_file():
            raise MomoError("role-not-pinned", f"role {rel!r} of process {pid!r} is not in the run inputs")
        if sha256_file(f) != pinned:
            raise MomoError("role-digest-mismatch", f"{f} no longer matches its pinned digest")
        return {"path": f"{entry['dir']}/{rel}", "sha256": pinned, "text": f.read_text(encoding="utf-8")}

    def agent_outcome(self, packet: dict, result: Any) -> Outcome:
        """Validate an agent's result against the packet: a malformed result fails the attempt."""
        problems: list[str] = []
        if not isinstance(result, dict) or result.get("status") not in ("succeeded", "failed"):
            problems.append("result: expected an object with status succeeded|failed")
        elif result["status"] == "succeeded":
            problems += check_shape(result.get("outputs", {}), packet["accepts"], "outputs")
            if packet.get("element") == "okf-sync#sync/compare" and not problems:
                if result["outputs"]["route"] not in ("update", "no-change"):
                    problems.append("unknown OKF sync route")
        agent = packet.get("role") or packet.get("instructions") or {}
        if problems:
            oc = Outcome("fail", reason="malformed result: " + "; ".join(problems))
        elif result["status"] == "failed":
            oc = Outcome("fail", reason=f"agent reported failure: {result.get('summary') or 'no summary'}")
        else:
            oc = Outcome(
                "complete",
                result.get("outputs") or {},
                {
                    "agent": {"path": agent.get("path"), "sha256": agent.get("sha256")},
                    "summary": result.get("summary"),
                },
            )
        oc.evidence = {
            "schema": ATTEMPT_SCHEMA,
            "attempt": packet["attempt"],
            "occurrence": packet["occurrence"],
            "element": packet["element"],
            "kind": oc.kind,
            "reason": oc.reason,
            "submitted": result,
        }
        return oc

    def submit_agent(self, step: Step, packet: dict, result: Any) -> dict:
        """Validate and submit an agent result for the packet's attempt (stale attempts refused)."""
        if step.pr.pid == "okf-sync":
            raise MomoError("okf-foreground-only", "Compare requires foreground reply")
        attempt = packet["attempt"]
        self.require_current(step.pr, step.occurrence, attempt)
        oc = scan_outcome(self.agent_outcome(packet, result))
        persist_agent(self.attempt_dir(attempt), oc)
        return {"attempt": attempt, "outcome": oc.kind, **self.submit(step, attempt, oc)}
