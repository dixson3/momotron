"""Execution adapters and the `run` loop (REQ-MOMO-007, REQ-MOMO-008).

Every adapter consumes the same context packet (``execution/attempts/<id>/packet.json``) and
produces the same result file (``result.json`` beside it). The runner, not the adapter,
records results and decisions.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

from . import ledger as L
from . import runner as R
from .bundle import Bundle
from .errors import MomoError

MAX_STEPS = 500


class Adapter:
    name = "base"

    def dispatch(self, bundle: Bundle, claimed: dict) -> str:
        """Start work for a claimed attempt. Returns 'done' (result file written or absent and
        known-terminal), 'handoff' (caller must submit) or 'background' (still running)."""
        raise NotImplementedError

    def probe(self, att: dict) -> str:
        """For resume: 'running' if the attempt is provably still live, else 'unknown'."""
        return "unknown"

    def preflight(self) -> None:
        """Fail before any claim when the adapter cannot run (REQ-MOMO-008.d)."""


class CurrentSession(Adapter):
    """Hand the packet to the calling session, which submits the result itself (REQ-MOMO-008.b)."""

    name = "current"

    def dispatch(self, bundle, claimed):
        aid = claimed["attempt"]
        bundle.ledger().transact(
            lambda s: L.set_receipt(s, aid, {"adapter": "current", "phase": "handed-off"})
        )
        return "handoff"


def run_script(bundle: Bundle, claimed: dict) -> None:
    """Execute a script task: argv vector, explicit cwd and env allowlist, no shell."""
    ctx = R.load(bundle)
    run = ctx.state["runs"][claimed["run"]]
    node = ctx.graph_for(run).nodes[claimed["node"]]
    packet = claimed["packet"]
    ex = node.executor or {}
    argv = R.expand_argv(ex["argv"], ctx, node, packet)
    cwd = packet["working_dir"]
    result_path = Path(packet["result_path"])
    try:
        p = subprocess.run(
            argv,
            cwd=cwd,
            env=R.script_env(ex.get("env", []), packet),
            capture_output=True,
            text=True,
            timeout=ex.get("timeout", R.SCRIPT_TIMEOUT),
        )
        log = (p.stdout + p.stderr)[-4000:]
        code = p.returncode
    except subprocess.TimeoutExpired as e:
        log, code = f"timeout after {e.timeout}s", None
    except OSError as e:
        log, code = f"could not launch: {e}", None
    (result_path.parent / "script.log").write_text(log)
    if L.read_result_file(result_path) is None:
        # Exit 0 alone never completes a node (REQ-MOMO-007.c).
        why = "exited 0 without a valid result file" if code == 0 else f"exit {code}"
        L.atomic_write(
            result_path,
            json.dumps(
                {
                    "status": "failed",
                    "summary": f"script {why}",
                    "outputs": {"exit": code, "log_tail": log[-500:]},
                    "artifacts": [],
                }
            ).encode(),
        )


def _adapter_for(name: str, adapters: dict[str, Adapter]) -> Adapter:
    if name not in adapters:
        raise MomoError("adapter-unknown", f"no adapter {name!r}")
    return adapters[name]


def default_adapters(cfg_values: dict | None = None, provenance: dict | None = None) -> dict[str, Adapter]:
    out: dict[str, Adapter] = {"current": CurrentSession()}
    try:
        from .adapters_ext import extended_adapters
    except ImportError:  # pragma: no cover - always present in the shipped tree
        return out
    out.update(extended_adapters(cfg_values or {}, provenance))
    return out


def run(
    bundle: Bundle,
    adapter: str = "current",
    controller=None,
    adapters: dict[str, Adapter] | None = None,
    max_steps: int = MAX_STEPS,
    max_review_cycles: int = 5,
    cfg=None,
) -> dict:
    """Coordinate claim → dispatch → submit → decide until work needs someone else."""
    from . import planning as P

    adapters = adapters or default_adapters()
    controller = controller or R.rules_controller
    steps: list[dict] = []
    probe_map = {a.name: a for a in adapters.values()}
    rec = P.recover_publication(bundle)
    if rec:
        steps.append({"publication": rec})
    P.reconcile(bundle, max_review_cycles)
    R.resume(bundle, probe=lambda att: probe_map.get(att.get("adapter"), CurrentSession()).probe(att))
    for _ in range(max_steps):
        P.reconcile(bundle, max_review_cycles)
        ctx = R.load(bundle, max_review_cycles=max_review_cycles)
        run_ = ctx.current_run()
        status = R.classify_run(ctx, run_)
        blk = L.publication_block(ctx.state)
        if blk is not None and blk["kind"] == "conflict":
            return {
                **status,
                "result": "blocked-human",
                "reason": blk["reason"],
                "publication_conflict": blk,
                "blocked": sorted(
                    set(status.get("blocked") or []) | {ctx.state["attempts"][blk["attempt"]]["node"]}
                ),
                "steps": steps,
            }
        # Decide any submitted attempts first (e.g. results recovered by resume or a session submit).
        pending = [
            a
            for a in ctx.state["attempts"].values()
            if a["state"] == "submitted" and run_ and a["run"] == run_["id"]
        ]
        if pending:
            att = pending[0]
            dec = controller(ctx, att["id"])
            out = R.decide(bundle, att["id"], dec, controller=getattr(controller, "__name__", "controller"))
            steps.append(
                {
                    "decided": att["id"],
                    "decision": out["decision"]["decision"],
                    "effect": out["decision"].get("effect"),
                }
            )
            continue
        if status["result"] != "work-ready" or run_ is None:
            return {**status, "steps": steps}
        node = ctx.graph_for(run_).nodes[status["ready"][0]]
        if node.builtin == "publish-candidate":
            out = P.publish(bundle, cfg)
            steps.append(
                {
                    "publish": node.id,
                    **{k: out[k] for k in ("attempt", "action", "reason", "candidate_revision") if k in out},
                }
            )
            continue
        if node.builtin == "review-candidate":
            try:
                out = P.start_candidate_review(bundle, max_review_cycles)
            except MomoError as e:
                if e.code in ("review-cycles-exhausted", "definition-drift", "bundle-invalid"):
                    return {
                        **status,
                        "result": "blocked-human",
                        "reason": e.message,
                        "error": e.to_json(),
                        "steps": steps,
                    }
                raise
            steps.append({"review_started": out["run"], "bound_attempt": out["bound_attempt"]})
            continue
        ex = node.executor or {}
        chosen = (
            "internal" if node.kind == "gateway" or ex.get("kind") == "script" else ex.get("adapter", adapter)
        )
        ad: Adapter = CurrentSession()
        if chosen != "internal":
            ad = _adapter_for(chosen, adapters)
            ad.preflight()  # a missing tool fails before any claim (REQ-MOMO-008.d)
        claimed = R.claim(bundle, node.id, claimant=f"run:{chosen}", adapter=chosen)
        steps.append({"claimed": claimed["attempt"], "adapter": chosen})
        if node.kind == "gateway":
            ctx2 = R.load(bundle)
            R.submit(
                bundle,
                claimed["attempt"],
                R.gateway_route(ctx2, ctx2.state["runs"][claimed["run"]], node),
                cfg=cfg,
            )
            continue
        if ex.get("kind") == "script":
            bundle.ledger().transact(
                lambda s, a=claimed["attempt"]: L.set_receipt(s, a, {"adapter": "script"})
            )
            run_script(bundle, claimed)
            R.submit(
                bundle,
                claimed["attempt"],
                json.loads(Path(claimed["packet"]["result_path"]).read_text()),
                cfg=cfg,
            )
            continue
        outcome = ad.dispatch(bundle, claimed)
        if outcome == "interrupted":
            steps.append({"interrupted": claimed["attempt"]})
            continue
        if outcome == "handoff":
            return {
                "result": "work-ready",
                "phase": run_["kind"],
                "attempt": claimed["attempt"],
                "node": node.id,
                "packet_path": claimed["packet_path"],
                "steps": steps,
                "instructions": "do the work described in the packet, then `momotron submit`",
            }
        if outcome == "background":
            return {
                "result": "in-progress",
                "phase": run_["kind"],
                "attempt": claimed["attempt"],
                "node": node.id,
                "steps": steps,
            }
        res = L.read_result_file(Path(claimed["packet"]["result_path"]))
        if res is None:
            res = {
                "status": "failed",
                "summary": f"{chosen} adapter finished without a valid result file",
                "outputs": {},
                "artifacts": [],
            }
        R.submit(bundle, claimed["attempt"], res, cfg=cfg)
    return {"result": "in-progress", "reason": f"stopped after {max_steps} steps", "steps": steps}
