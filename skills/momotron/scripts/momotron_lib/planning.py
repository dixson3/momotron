"""First-class planning execution (REQ-MOMO-014).

Planning runs the same runner, adapters, packets, attempts and recovery as review and product
runs, but binds a different identity: the **frozen planning workflow** (``planning/workflow/``,
digest ``workflow_digest``), never the candidate definition. Candidate revisions change the
definition digest; they never change or invalidate the running workflow.

Lifecycle, recorded under ``state["planning"]``:

* ``start`` freezes the workflow closure, records objective/params/authorization and creates
  round 1 (process ``planning_process``, node prefix ``planning/``).
* A ``candidate: stage`` agent node drafts into ``execution/attempts/<id>/candidate/``; the
  runner validates a frozen copy on submit (``staged``).
* ``publish-candidate`` (runner-owned) moves the validated copy into the definition under a
  base-revision/digest check, with a durable prepared intent and crash reconciliation.
* ``review-candidate`` (runner-owned) starts a review run bound to the published candidate,
  only with recorded human authorization or by a human ``review start``; the review outcome
  (approved / revision-requested / rejected) is returned to the planning attempt.
* A round ends when its run completes. ``revision-requested`` starts the next round
  (process ``revision_process``, prefix ``revision/``) while the revision budget lasts;
  rejection, a stopped scope and budget exhaustion wait for a human.

Planning never records an approval; only the review process's designated gate does.
"""

from __future__ import annotations

import hashlib
import os
import shutil
from pathlib import Path
from typing import Any

from . import graph as gmod
from . import ledger as L
from .bundle import (
    DEFINITION_MEMBERS,
    SKIP_NAMES,
    WORKFLOW_ROOT,
    Bundle,
    freeze_into,
    freeze_workflow,
    sha256_file,
)
from .errors import MomoError

TERMINAL = ("approved", "rejected", "stopped", "candidate-ready", "revision-exhausted", "cancelled")
REVISABLE = ("rejected", "stopped", "candidate-ready", "cancelled")
WAIT_REASONS = {
    "approved": "planning ended with an approved candidate",
    "rejected": "the candidate was rejected at the approval gate; a human decides whether to revise "
    "(`momotron plan revise`) — rejection never starts a revision by itself",
    "stopped": "the planning round stopped before review (for example, scope was not approved); "
    "a human may start a revision round with `momotron plan revise`",
    "candidate-ready": "the planning workflow published a candidate without a review step; start a review "
    "with `momotron review start`",
    "revision-exhausted": "the review requested revision but the revision-round budget is spent; "
    "a human may extend it with `momotron plan extend`",
    "cancelled": "planning was cancelled; `momotron plan revise` starts a new round",
}
OUTCOMES = {"approved": "approved", "revision-required": "revision-requested", "rejected": "rejected"}


def _R():
    from . import runner

    return runner


def _human(actor: str | None, what: str) -> None:
    if not _R().is_human(actor):
        raise MomoError("human-required", f"{what} requires a named human --actor")


def remaining_rounds(pl: dict) -> int:
    used = sum(1 for r in pl["rounds"] if r["kind"] == "revision")
    return pl["max_revision_rounds"] + pl.get("extensions", 0) - used


def _planning(state: dict) -> dict:
    pl = state.get("planning")
    if not pl:
        raise MomoError("no-planning", "this bundle has no planning lifecycle; run `momotron plan start`")
    return pl


def _latest_run(state: dict) -> dict | None:
    pl = state.get("planning")
    if not pl or not pl["rounds"]:
        return None
    return state["runs"].get(pl["rounds"][-1]["run"])


# ------------------------------------------------------------------- start


def start(
    bundle: Bundle,
    cfg,
    actor: str,
    planning_process: str | None = None,
    revision_process: str | None = None,
    max_rounds: int | None = None,
    params: dict | None = None,
    request: str | None = None,
    authorize: bool = False,
    evidence: str | None = None,
    declared_bindings: list[str] | None = None,
) -> dict:
    _human(actor, "starting planning")
    from .bundle import RESERVED_BINDINGS

    declared_bindings = sorted(set(declared_bindings or []))
    bad = [n for n in declared_bindings if n in RESERVED_BINDINGS or not n or "=" in n]
    if bad:
        raise MomoError("binding-invalid", f"invalid planning binding names {bad}")
    ppid = planning_process or cfg.values["planning_process"]
    rpid = revision_process or cfg.values["revision_process"]
    mr = cfg.values["max_revision_rounds"] if max_rounds is None else max_rounds
    if not isinstance(mr, int) or not 0 <= mr <= 20:
        raise MomoError("config-invalid", "max revision rounds must be between 0 and 20")
    params = dict(params or {})

    def mut(state):
        if state.get("planning"):
            raise MomoError(
                "planning-exists",
                "planning already started for this bundle; resume with "
                "`momotron run`, or start another round with `momotron plan revise`",
            )
        if state.get("locked_digest"):
            raise MomoError("definition-locked", "product execution has started; create a successor")
        ctx = _R()._ctx_in_txn(bundle, state, 5)
        if ctx.approval["state"] == "current":
            raise MomoError("already-approved", "the current definition is already approved")
        freeze_workflow(bundle, cfg, ppid, rpid)
        declared: set[str] = set()
        for pid in (ppid, rpid):
            declared |= set(bundle.process(pid, WORKFLOW_ROOT).get("parameters") or {})
        unknown = sorted(set(params) - declared)
        if unknown:
            raise MomoError(
                "param-invalid", f"unknown planning parameters {unknown} (declared: {sorted(declared)})"
            )
        gmod.build_planning_graph(bundle, ppid, "planning/", params)
        gmod.build_planning_graph(bundle, rpid, "revision/", params)
        at = L.now()
        cand = {"revision": 0, "digest": ctx.digest, "at": at, "source": "bootstrap"}
        state["planning"] = {
            "status": "active",
            "planning_process": ppid,
            "revision_process": rpid,
            "workflow_digest": bundle.workflow_digest(),
            "objective": bundle.plan()["objective"],
            "params": params,
            "started_by": actor,
            "started_at": at,
            "review_authorization": (
                {"actor": actor, "evidence": evidence or "authorized at planning start", "at": at}
                if authorize
                else None
            ),
            "max_revision_rounds": mr,
            "extensions": 0,
            "extension_log": [],
            "rounds": [],
            "candidate": cand,
            "candidate_history": [cand],
            "publication": None,
            "publication_conflicts": [],
            "questions": {},
            "decisions": [],
            "declared_bindings": declared_bindings,
        }
        ctx._workflow_digest = None
        rid = new_round(ctx, state, "planning")
        return {"run": rid, "workflow_digest": state["planning"]["workflow_digest"]}

    _, out = bundle.ledger().transact(mut, event=f"planning started by {actor}")
    if request:
        req = bundle.path / "references" / "request.md"
        req.parent.mkdir(exist_ok=True)
        if not req.exists():  # verbatim: no trailing-newline or line-ending normalization
            with open(req, "w", encoding="utf-8", newline="") as fh:
                fh.write(request)
    bundle.log(
        f"planning started by {actor}: workflow `{ppid}` (revision `{rpid}`), "
        f"digest {out['workflow_digest'][:12]}"
    )
    bundle.write_index()
    return dict(out, planning_process=ppid, revision_process=rpid)


def binding_names(bundle: Bundle, state: dict | None = None) -> dict[str, list[str]]:
    """Logical planning-binding names and where each is declared, independent of the product
    plan: every logical ``executor.cwd`` in the frozen planning and revision workflows, plus
    names declared with ``plan start --planning-binding``. Derived from frozen state, so it
    survives candidate publication, resume and relocation unchanged."""
    from .bundle import RESERVED_BINDINGS

    state = state if state is not None else bundle.ledger().read()
    pl = state.get("planning") or {}
    out: dict[str, list[str]] = {}
    for n in pl.get("declared_bindings") or []:
        out.setdefault(n, []).append("declared")
    if not pl:
        return out
    for pid, prefix in ((pl.get("planning_process"), "planning/"), (pl.get("revision_process"), "revision/")):
        if not pid:
            continue
        try:
            g = gmod.build_planning_graph(bundle, pid, prefix, pl.get("params"))
        except MomoError:
            continue
        for node in g.nodes.values():
            cwd = (node.executor or {}).get("cwd")
            if cwd and cwd not in RESERVED_BINDINGS:
                src = f"workflow:{node.id}"
                if src not in out.setdefault(cwd, []):
                    out[cwd].append(src)
    return out


def new_round(ctx, state: dict, kind: str) -> str:
    """Create the next planning round's run (inside a transaction)."""
    pl = state["planning"]
    n = len(pl["rounds"]) + 1
    pid = pl["planning_process"] if kind == "planning" else pl["revision_process"]
    prefix = "planning/" if kind == "planning" else "revision/"
    rid = f"planning-{n}"
    g = gmod.build_planning_graph(ctx.bundle, pid, prefix, pl.get("params"))
    wf = ctx.bundle.workflow_closure() or {}
    run = L.new_run(
        state,
        rid,
        "planning",
        pl["workflow_digest"],
        list(g.nodes),
        (wf.get("processes") or {}).get(pid, {}).get("digest"),
    )
    run.update(process=pid, prefix=prefix, round=n)
    ctx.graphs[f"planning:{rid}"] = g
    pl["rounds"].append(
        {
            "n": n,
            "kind": kind,
            "run": rid,
            "process": pid,
            "outcome": None,
            "review_run": None,
            "started_at": L.now(),
            "candidate_revision": pl["candidate"]["revision"],
        }
    )
    _R().settle(ctx, run)
    return rid


# --------------------------------------------------------------- reconcile


def _finish(ctx, state: dict, att: dict, result: dict, decision: str, reason: str) -> None:
    """Record a runner-owned result and decision for a builtin attempt."""
    run = state["runs"][att["run"]]
    node = ctx.graph_for(run).nodes[att["node"]]
    nstate = run["nodes"][att["node"]]
    att["result"] = ctx.bundle.ledger().put_blob("results", L.validate_result(result))
    applied = {"decision": decision, "reason": reason, "evidence": [], "controller": "runner", "at": L.now()}
    if decision == "accept":
        nstate["state"] = "succeeded"
        applied["effect"] = "succeeded"
    elif decision == "retry" and nstate["cycles"] < node.rework:
        nstate["cycles"] += 1
        nstate["state"] = "pending"
        applied["effect"] = f"retry {nstate['cycles']}/{node.rework}"
    else:
        nstate["state"] = "blocked"
        if decision == "retry":
            att["exhausted"] = True
            applied["effect"] = "rework budget exhausted: blocked for human recovery"
        else:
            applied["effect"] = "blocked"
    att["state"] = "decided"
    att["decision"] = applied
    state["decisions"][att["id"]] = applied


def round_outcome(ctx, run: dict) -> tuple[str, str | None]:
    g = ctx.graph_for(run)
    reviews = [n for n in g.ordered() if n.builtin == "review-candidate"]
    if not reviews:
        return "candidate-ready", None
    for n in reversed(reviews):
        if run["nodes"][n.id]["state"] == "succeeded":
            latest = _R()._latest_result(ctx, run, n.id)
            if latest:
                out = latest["result"]["outputs"]
                return out.get("outcome", "stopped"), out.get("review_run")
    return "stopped", None


def _advance(ctx, state: dict, outcome: str) -> None:
    pl = state["planning"]
    if outcome == "revision-requested":
        if remaining_rounds(pl) > 0:
            new_round(ctx, state, "revision")
        else:
            pl["status"] = "revision-exhausted"
        return
    pl["status"] = outcome if outcome in TERMINAL else "stopped"


def reconcile_in_txn(ctx, state: dict) -> list[str]:
    """Bind review outcomes back to planning attempts, finish rounds, advance the lifecycle."""
    pl = state.get("planning")
    if not pl:
        return []
    changes: list[str] = []
    for att in list(state["attempts"].values()):
        rr_id = (att.get("receipt") or {}).get("review_run")
        if att["state"] != "running" or att.get("adapter") != "builtin" or not rr_id:
            continue
        prun = state["runs"].get(att["run"])
        if not prun or prun["status"] != "active":
            continue
        rr = state["runs"].get(rr_id)
        if rr is None or rr["status"] == "active":
            continue
        if rr["status"] in OUTCOMES:
            outcome = OUTCOMES[rr["status"]]
            _finish(
                ctx,
                state,
                att,
                {
                    "status": "succeeded",
                    "summary": f"review {rr_id} ended {rr['status']}",
                    "outputs": {
                        "outcome": outcome,
                        "route": outcome,
                        "review_run": rr_id,
                        "candidate_revision": rr.get("candidate_revision"),
                        "candidate_digest": rr["digest"],
                    },
                    "artifacts": [],
                },
                "accept",
                f"bound review run {rr_id} reached {rr['status']}",
            )
        else:
            _finish(
                ctx,
                state,
                att,
                {
                    "status": "failed",
                    "summary": f"review {rr_id} was {rr['status']} before an outcome",
                    "outputs": {"review_run": rr_id},
                    "artifacts": [],
                },
                "retry",
                f"bound review run {rr_id} is {rr['status']}; the review must run again",
            )
        changes.append(att["id"])

    run = _latest_run(state)
    if pl["status"] == "active" and run is not None:
        rnd = pl["rounds"][-1]
        if run["status"] == "active":
            _R().settle(ctx, run)
        if run["status"] == "completed" and rnd["outcome"] is None:
            outcome, review_run = round_outcome(ctx, run)
            rnd.update(outcome=outcome, review_run=review_run, finished_at=L.now())
            changes.append(f"round {rnd['n']}: {outcome}")
            _advance(ctx, state, outcome)
        elif run["status"] == "active" and ctx.approval["state"] == "current":
            # Approved through a review not bound to this round: planning ends; it never
            # outlives a current approval (no overlapping planning/product mutation).
            run["status"] = "superseded"
            for aid in [a for n in run["nodes"].values() for a in n["attempts"]]:
                a = state["attempts"][aid]
                if a["state"] == "running":
                    a["state"] = "abandoned"
            rnd.update(
                outcome="approved",
                review_run=ctx.approval["approval"].get("review_run"),
                finished_at=L.now(),
                note="approved outside this round's review",
            )
            pl["status"] = "approved"
            changes.append(f"round {rnd['n']}: approved externally")
    return changes


def reconcile(bundle: Bundle, max_review_cycles: int = 5) -> list[str]:
    st = bundle.ledger().read()
    if not st.get("planning"):
        return []

    def mut(state):
        ctx = _R()._ctx_in_txn(bundle, state, max_review_cycles)
        return reconcile_in_txn(ctx, state)

    _, out = bundle.ledger().transact(mut, event="planning reconciled", skip_if_unchanged=True)
    return out


# ------------------------------------------------------------ candidates


def prepare_stage(ctx, state: dict, att: dict) -> None:
    """Seed the attempt's candidate directory with the current definition (claim time)."""
    pl = _planning(state)
    cand = L.attempt_dir(ctx.bundle.path, att["id"]) / "candidate"
    if cand.exists():
        shutil.rmtree(cand)
    cand.mkdir(parents=True)
    shutil.copy2(ctx.bundle.path / "plan.yaml", cand / "plan.yaml")
    if (ctx.bundle.path / "plan-assets").is_dir():
        shutil.copytree(ctx.bundle.path / "plan-assets", cand / "plan-assets", symlinks=True)
    else:
        (cand / "plan-assets").mkdir()
    att["stage"] = {
        "base_revision": pl["candidate"]["revision"],
        "base_digest": pl["candidate"]["digest"],
        "disk_digest": ctx.digest,
        "dir": cand.relative_to(ctx.bundle.path).as_posix(),
    }


def validate_stage(ctx, att: dict, cfg=None) -> dict:
    """Validate the staged candidate as a frozen bundle copy; returns an acceptance-check record."""
    adir = L.attempt_dir(ctx.bundle.path, att["id"])
    cand, val = adir / "candidate", adir / "validated"

    def check(passed: bool, output: str) -> dict:
        return {
            "name": "candidate-valid",
            "argv": ["momotron:validate-candidate"],
            "exit": 0 if passed else 1,
            "passed": passed,
            "output": output[-2000:],
        }

    if not (cand / "plan.yaml").is_file():
        return check(False, "candidate_dir has no plan.yaml")
    links = [p.relative_to(cand).as_posix() for p in cand.rglob("*") if p.is_symlink()]
    if links:
        return check(False, f"candidate contains symlinks: {links}")
    if val.exists():
        shutil.rmtree(val)
    val.mkdir()
    shutil.copy2(cand / "plan.yaml", val / "plan.yaml")
    if (cand / "plan-assets").is_dir():
        shutil.copytree(cand / "plan-assets", val / "plan-assets")
    try:
        vb = Bundle(val)
        plan = vb.plan()
        if plan["id"] != ctx.bundle.id:
            return check(False, f"candidate plan id {plan['id']!r} differs from bundle id {ctx.bundle.id!r}")
        if not plan["steps"]:
            return check(False, "a candidate must define at least one step")
        if cfg is None:
            from .config import resolve_for_bundle

            cfg = resolve_for_bundle(ctx.bundle.path)
        freeze_into(val, plan, cfg)
        v = vb.validate()
        if not v["valid"]:
            return check(False, "; ".join(p["message"] for p in v["problems"]))
        digest = vb.definition_digest()
    except MomoError as e:
        return check(False, f"{e.code}: {e.message}")
    stage = att.get("stage") or {}
    att["staged"] = {
        "base_revision": stage.get("base_revision"),
        "base_digest": stage.get("base_digest"),
        "digest": digest,
        "dir": val.relative_to(ctx.bundle.path).as_posix(),
    }
    return check(True, f"candidate valid; staged digest {digest[:12]}")


# ------------------------------------------------------------ publication


#: Test-only fault injection: called as ``FAULT_HOOK(point, path)`` at every durability
#: boundary of a publication (``prepare:copied``, ``<member>:staged``, ``<member>:moved-old``,
#: ``<member>:installed``, ``<member>:done``, ``applied``). ``None`` in production.
FAULT_HOOK = None


def _fault(point: str, path: Path | None = None) -> None:
    if FAULT_HOOK is not None:
        FAULT_HOOK(point, path)


def _publish_lock(bundle: Bundle):
    """Serializes publish/recovery/freeze across processes (outer to the ledger lock)."""
    return bundle.ledger().publication_locked()


def _member_digest(root: Path, member: str) -> str | None:
    return _path_digest(root / member)


def _path_digest(p: Path) -> str | None:
    """Digest of one definition member (file or directory); ``None`` when absent."""
    if p.is_file():
        return sha256_file(p)
    if not p.is_dir():
        return None
    h = hashlib.sha256()
    for f in sorted(p.rglob("*")):
        if f.is_file() and not any(x in SKIP_NAMES for x in f.parts):
            h.update(f"{f.relative_to(p).as_posix()}\0{sha256_file(f)}\n".encode())
    return h.hexdigest()


def _fsync_file(p: Path) -> None:
    fd = os.open(p, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _fsync_tree(p: Path) -> None:
    """fsync every file and directory under ``p`` (and ``p`` itself), deepest first."""
    if p.is_file():
        _fsync_file(p)
        return
    if not p.is_dir():
        return
    for f in sorted(p.rglob("*"), key=lambda x: len(x.parts), reverse=True):
        if f.is_file():
            _fsync_file(f)
        elif f.is_dir():
            L._fsync_dir(f)
    L._fsync_dir(p)


def _remove(p: Path) -> None:
    if p.is_dir() and not p.is_symlink():
        shutil.rmtree(p)
    elif p.exists() or p.is_symlink():
        p.unlink()


def _copy_member(s: Path, d: Path) -> None:
    if s.is_file():
        shutil.copy2(s, d)
    elif s.is_dir():
        shutil.copytree(s, d, ignore=shutil.ignore_patterns(*SKIP_NAMES))
    _fsync_tree(d)


def _copy_members(src: Path, dst: Path) -> None:
    dst.mkdir(parents=True)
    for m in DEFINITION_MEMBERS:
        if (src / m).exists():
            _copy_member(src / m, dst / m)
    _fsync_tree(dst)
    L._fsync_dir(dst.parent)


def _intermediates(root: Path, m: str) -> tuple[Path, Path]:
    return root / f".{m}.pubtmp", root / f".{m}.pubold"


def _apply_member(root: Path, new: Path, m: str, rec: dict) -> None:
    """Replace one member: verified temp copy → move current aside → install → drop old.

    Every rename is followed by a directory fsync. A crash leaves at most one temp and one old
    intermediate, which :func:`_normalize_member` resolves against the recorded digests.
    """
    dst = root / m
    if _path_digest(dst) == rec["new"]:
        return  # idempotent: already published
    tmp, old = _intermediates(root, m)
    for x in (tmp, old):
        _remove(x)
    src = new / m
    if src.exists():
        _copy_member(src, tmp)
        _fault(f"{m}:staged", tmp)
        if _path_digest(tmp) != rec["new"]:
            raise MomoError("staged-tampered", f"the staged copy of {m} does not match its recorded digest")
    if src.is_file() and (dst.is_file() or not dst.exists()):
        # A file member is replaced by one atomic rename: it is never absent, so the bundle
        # (whose identity lives in plan.yaml) stays loadable at every crash point. The prior
        # content is preserved in the publication's verified ``old/`` copy.
        os.replace(tmp, dst)
        L._fsync_dir(root)
        _fault(f"{m}:installed", dst)
        _fault(f"{m}:done", dst)
        return
    if dst.exists():
        os.replace(dst, old)
        L._fsync_dir(root)
        _fault(f"{m}:moved-old", old)
    if src.exists():
        os.replace(tmp, dst)
        L._fsync_dir(root)
        _fault(f"{m}:installed", dst)
    _remove(old)
    L._fsync_dir(root)
    _fault(f"{m}:done", dst)


def _apply(bundle: Bundle, pub: dict, fail_after: int | None = None) -> None:
    """Replace each definition member from the durable ``new/`` copy (rename-based per member)."""
    new = bundle.path / pub["dir"] / "new"
    recs = _member_records(bundle, pub)
    for i, m in enumerate(DEFINITION_MEMBERS):
        if fail_after is not None and i == fail_after:
            raise RuntimeError(f"injected publication crash before member {m}")
        _apply_member(bundle.path, new, m, recs[m])
    _fault("applied", bundle.path)


def _member_records(bundle: Bundle, pub: dict) -> dict:
    """Per-member ``{old, new}`` digests recorded in the intent. Intents written before member
    digests were recorded fall back to the copies themselves (no copy-damage detection)."""
    if pub.get("members"):
        return pub["members"]
    pdir = bundle.path / pub["dir"]
    return {
        m: {"old": _member_digest(pdir / "old", m), "new": _member_digest(pdir / "new", m)}
        for m in DEFINITION_MEMBERS
    }


def _normalize_member(root: Path, m: str, rec: dict) -> str | None:
    """Resolve rename intermediates after a crash. Returns ``"new"``/``"old"`` when the live
    member equals a recorded digest (leftover intermediates removed), else ``None`` — the
    intermediates are then left in place for human reconciliation."""
    dst = root / m
    tmp, old = _intermediates(root, m)
    if not dst.exists() and not dst.is_symlink():
        if rec["new"] is not None and tmp.exists() and _path_digest(tmp) == rec["new"]:
            os.replace(tmp, dst)  # crash between the two renames: finish installing
            L._fsync_dir(root)
        elif (
            rec["old"] is not None
            and rec["new"] is not None
            and old.exists()
            and _path_digest(old) == rec["old"]
        ):
            os.replace(old, dst)  # the temp copy is unusable: put the prior member back
            L._fsync_dir(root)
    cur = _path_digest(dst)
    state = "new" if cur == rec["new"] else "old" if cur == rec["old"] else None
    if state is None:
        return None
    for x in (tmp, old):
        _remove(x)
    L._fsync_dir(root)
    return state


def _commit(bundle: Bundle) -> dict:
    def mut(state):
        pl = _planning(state)
        pub = pl.get("publication")
        if not pub:
            return {"already": True}
        R = _R()
        ctx = R._ctx_in_txn(bundle, state, 5)
        if ctx.digest != pub["staged_digest"]:
            raise MomoError("publish-mismatch", "the definition on disk does not match the staged candidate")
        rev = pl["candidate"]["revision"] + 1
        cand = {
            "revision": rev,
            "digest": ctx.digest,
            "at": L.now(),
            "source": "publish",
            "attempt": pub["attempt"],
            "source_attempt": pub["source_attempt"],
            "publication": pub["dir"],
            "base_revision": pub["base_revision"],
        }
        pl["candidate"] = cand
        pl["candidate_history"].append(cand)
        pl["publication"] = None
        att = state["attempts"][pub["attempt"]]
        _finish(
            ctx,
            state,
            att,
            {
                "status": "succeeded",
                "summary": f"published candidate revision {rev}",
                "outputs": {"candidate_revision": rev, "candidate_digest": ctx.digest},
                "artifacts": [],
            },
            "accept",
            "validated candidate published",
        )
        R.post_mutation(ctx, state, state["runs"][att["run"]])
        return {"published": True, "candidate_revision": rev, "digest": ctx.digest}

    _, out = bundle.ledger().transact(mut, event="candidate published")
    if out.get("published"):
        bundle.log(f"candidate revision {out['candidate_revision']} published (digest {out['digest'][:12]})")
        bundle.write_index()
    return out


def _recover_locked(bundle: Bundle) -> dict | None:
    pl = bundle.ledger().read().get("planning")
    pub = pl and pl.get("publication")
    if not pub:
        return None
    recs = _member_records(bundle, pub)
    states = {m: _normalize_member(bundle.path, m, recs[m]) for m in DEFINITION_MEMBERS}
    _cleanup_tempfiles(bundle.path)
    if bundle.definition_digest() == pub["staged_digest"]:
        return dict(_commit(bundle), recovered="committed")
    pdir = bundle.path / pub["dir"]
    consistent = all(s is not None for s in states.values())
    new_ok = (
        (pdir / "new" / "plan.yaml").is_file()
        and Bundle(pdir / "new").definition_digest() == pub["staged_digest"]
        and all(_member_digest(pdir / "new", m) == recs[m]["new"] for m in DEFINITION_MEMBERS)
    )
    apply_error = None
    if consistent and new_ok:
        try:
            _apply(bundle, pub)
        except MomoError as e:  # a copy damaged during roll-forward: becomes a conflict below
            apply_error = e.message
            states = {m: _normalize_member(bundle.path, m, recs[m]) for m in DEFINITION_MEMBERS}
        if apply_error is None and bundle.definition_digest() == pub["staged_digest"]:
            return dict(_commit(bundle), recovered="rolled-forward")
    if consistent and all(s == "old" for s in states.values()):
        reason = (
            "interrupted publication could not roll forward because its staged copy is damaged; "
            "the definition is unchanged — recover with retry to draft and publish again"
        )
    else:
        unresolved = sorted(m for m, s in states.items() if s is None)
        reason = (
            "interrupted publication left the definition matching neither the prior nor the staged "
            f"candidate (unresolved members: {unresolved or 'staged copy damaged'}); the prior copy is "
            f"preserved at {pub['dir']}/old — restore it or `plan adopt`, then `recover`"
        )
    if apply_error:
        reason += f" ({apply_error})"

    def mut(state):
        p = _planning(state)
        cur = p.get("publication")
        if not cur:
            return None
        L.interrupt(state, cur["attempt"], reason)
        p["publication_conflicts"].append(dict(cur, reason=reason, at=L.now()))
        p["publication"] = None
        return cur["attempt"]

    _, aid = bundle.ledger().transact(mut, event="publication conflict")
    return {"recovered": "conflict", "attempt": aid, "reason": reason}


def _cleanup_tempfiles(root: Path) -> None:
    """Remove atomic-write temp files left by a crash inside a file member's replacement."""
    for m in DEFINITION_MEMBERS:
        for t in root.glob(f".{m}.*.tmp"):
            _remove(t)


def recover_publication(bundle: Bundle) -> dict | None:
    if not (bundle.ledger().read().get("planning") or {}).get("publication"):
        return None
    with _publish_lock(bundle):
        return _recover_locked(bundle)


def publish(bundle: Bundle, cfg=None, fail_after: int | None = None) -> dict:
    """Runner-owned candidate publication (REQ-MOMO-014.c)."""
    with _publish_lock(bundle):
        _recover_locked(bundle)

        def mut(state):
            R = _R()
            pl = _planning(state)
            L.require_no_publication(state, "publishing a candidate")
            ctx = R._ctx_in_txn(bundle, state, 5)
            prun = ctx.active_planning()
            if prun is None:
                raise MomoError("no-run", "no active planning round")
            run = state["runs"][prun["id"]]
            R.settle(ctx, run)
            g = ctx.graph_for(run)
            node = next((n for n in R.ready_nodes(ctx, run) if n.builtin == "publish-candidate"), None)
            if node is None:
                raise MomoError("not-ready", "no publish-candidate node is ready")
            att = L.claim(state, run["id"], node.id, "runner", "builtin")
            att["receipt"] = {"adapter": "builtin", "op": "publish-candidate", "recorded_at": L.now()}

            def block(code: str, why: str) -> dict:
                _finish(
                    ctx,
                    state,
                    att,
                    {"status": "failed", "summary": why, "outputs": {"reason": code}, "artifacts": []},
                    "block",
                    why,
                )
                R.post_mutation(ctx, state, run)
                return {"action": "blocked", "attempt": att["id"], "reason": code, "message": why}

            if state.get("locked_digest") or ctx.approval["state"] == "current":
                return block(
                    "already-approved", "the definition is approved or locked; planning cannot publish"
                )
            src_id = gmod.staging_source(g, node.id)
            src = None
            for aid in reversed(run["nodes"][src_id]["attempts"] if src_id else []):
                a = state["attempts"][aid]
                if (
                    a["state"] == "decided"
                    and (a.get("decision") or {}).get("decision") == "accept"
                    and a.get("staged")
                ):
                    src = a
                    break
            if src is None:
                return block("no-staged-candidate", f"no accepted, validated staged candidate from {src_id}")
            staged = src["staged"]
            if staged["base_revision"] != pl["candidate"]["revision"]:
                return block(
                    "stale-candidate",
                    f"candidate was drafted from revision {staged['base_revision']} but "
                    f"revision {pl['candidate']['revision']} is current; it cannot replace the newer one",
                )
            if ctx.digest != pl["candidate"]["digest"]:
                return block(
                    "definition-drift",
                    "the definition on disk differs from the recorded candidate; "
                    "record the manual edit with `momotron plan adopt` or restore it",
                )
            if staged["digest"] == ctx.digest:
                _finish(
                    ctx,
                    state,
                    att,
                    {
                        "status": "succeeded",
                        "summary": "candidate unchanged",
                        "outputs": {
                            "candidate_revision": pl["candidate"]["revision"],
                            "candidate_digest": ctx.digest,
                            "unchanged": True,
                        },
                        "artifacts": [],
                    },
                    "accept",
                    "staged candidate equals the current one",
                )
                R.post_mutation(ctx, state, run)
                return {"action": "unchanged", "attempt": att["id"]}
            rel = f"planning/publications/{len(pl['candidate_history']):03d}-{L.attempt_dir(bundle.path, att['id']).name}"
            pdir = bundle.path / rel
            if pdir.exists():
                shutil.rmtree(pdir)
            members = {
                m: {
                    "old": _member_digest(bundle.path, m),
                    "new": _member_digest(bundle.path / staged["dir"], m),
                }
                for m in DEFINITION_MEMBERS
            }
            _copy_members(bundle.path / staged["dir"], pdir / "new")
            _copy_members(bundle.path, pdir / "old")
            _fault("prepare:copied", pdir)
            if Bundle(pdir / "new").definition_digest() != staged["digest"] or any(
                _member_digest(pdir / "new", m) != r["new"] for m, r in members.items()
            ):
                return block("staged-tampered", "the validated staged copy no longer matches its digest")
            if any(_member_digest(pdir / "old", m) != r["old"] for m, r in members.items()):
                return block("backup-damaged", "the backup of the current definition does not verify")
            pl["publication"] = {
                "phase": "prepared",
                "attempt": att["id"],
                "source_attempt": src["id"],
                "dir": rel,
                "base_digest": ctx.digest,
                "base_revision": pl["candidate"]["revision"],
                "staged_digest": staged["digest"],
                "members": members,
                "at": L.now(),
            }
            return {"action": "prepared", "attempt": att["id"], "publication": pl["publication"]}

        _, out = bundle.ledger().transact(mut, event="publication prepared")
        if out["action"] != "prepared":
            return out
        _apply(bundle, out["publication"], fail_after)
        return dict(_commit(bundle), attempt=out["attempt"])


# ---------------------------------------------------------------- review


def start_candidate_review(bundle: Bundle, max_review_cycles: int = 5) -> dict:
    """Start the review of the published candidate under recorded human authorization."""
    st = bundle.ledger().read()
    pl = _planning(st)
    auth = pl.get("review_authorization")
    if not auth:
        raise MomoError(
            "review-authorization-required",
            "starting a review needs a human: `momotron review start` or `momotron plan authorize`",
        )
    L.require_no_publication(st, "starting a review")  # before reading a possibly mixed definition
    if bundle.definition_digest() != pl["candidate"]["digest"]:
        raise MomoError(
            "definition-drift",
            "the definition on disk differs from the published candidate; adopt or restore it before review",
        )
    bundle.require_valid()
    R = _R()

    def mut(state):
        ctx = R._ctx_in_txn(bundle, state, max_review_cycles)
        out = R.open_review(ctx, state, auth["actor"], max_review_cycles, False, via="planning-authorization")
        if not out["bound_attempt"]:
            raise MomoError("not-ready", "no review-candidate node is ready")
        return out

    _, out = bundle.ledger().transact(
        mut, event=f"review started under {auth['actor']}'s planning authorization"
    )
    bundle.log(
        f"review run `{out['run']}` started under {auth['actor']}'s authorization "
        f"(planning attempt {out['bound_attempt']})"
    )
    return out


# --------------------------------------------------------------- questions


def register_questions(state: dict, att: dict, res: dict) -> list[str]:
    """Durable human questions from a planning result. Agent-supplied answers are ignored."""
    qs = (res.get("outputs") or {}).get("questions")
    if isinstance(qs, str):
        qs = [qs]
    if not isinstance(qs, list):
        return []
    pl = _planning(state)
    ids = []
    for q in qs:
        text = q.get("text") if isinstance(q, dict) else q
        if not isinstance(text, str) or not text.strip():
            continue
        qid = f"q{len(pl['questions']) + 1}"
        pl["questions"][qid] = {
            "node": att["node"],
            "run": att["run"],
            "attempt": att["id"],
            "text": text.strip(),
            "status": "open",
            "asked_at": L.now(),
        }
        ids.append(qid)
    if ids:
        att["questions"] = att.get("questions", []) + ids
    return ids


def answer(bundle: Bundle, qid: str, text: str, actor: str) -> dict:
    _human(actor, "answering a planning question")
    if not text or not text.strip():
        raise MomoError("evidence-required", "an answer needs --text")

    def mut(state):
        R = _R()
        pl = _planning(state)
        q = pl["questions"].get(qid)
        if q is None:
            raise MomoError("unknown-question", f"no question {qid!r}")
        if q["status"] == "cancelled":
            raise MomoError("question-cancelled", f"{qid} belongs to a cancelled planning lifecycle")
        if q["status"] != "open":
            raise MomoError("already-answered", f"{qid} was answered by {q['answer']['actor']}")
        q["status"] = "answered"
        q["answer"] = {"text": text, "actor": actor, "at": L.now()}
        ctx = R._ctx_in_txn(bundle, state, 5)
        att = state["attempts"][q["attempt"]]
        run = state["runs"][att["run"]]
        released = False
        nstate = run["nodes"][att["node"]]
        if (
            not R._open_questions(state, att["id"])
            and run["status"] == "active"
            and nstate["state"] == "blocked"
            and nstate["attempts"][-1] == att["id"]
        ):
            nstate["state"] = "pending"
            released = True
        R.post_mutation(ctx, state, run if run["status"] == "active" else None)
        return {"question": qid, "node": att["node"], "released": released}

    _, out = bundle.ledger().transact(mut, event=f"question {qid} answered by {actor}")
    return out


# ----------------------------------------------------------------- packets


def packet_section(ctx, run: dict) -> dict:
    pl = ctx.planning
    reviews = [
        {
            "run": r["id"],
            "status": r["status"],
            "candidate_revision": r.get("candidate_revision"),
            "digest": r["digest"][:12],
        }
        for r in ctx.state["runs"].values()
        if r["kind"] == "review"
    ]
    rdir = ctx.bundle.path / "reviews"
    return {
        "status": pl["status"],
        "round": run.get("round"),
        "round_kind": "planning"
        if run.get("prefix") == "planning/"
        else ("revision" if run.get("prefix") else None),
        "remaining_revision_rounds": remaining_rounds(pl),
        "objective": pl["objective"],
        "params": pl["params"],
        "candidate": pl["candidate"],
        "questions": [
            dict(
                id=k,
                **{x: v[x] for x in ("node", "text", "status")},
                answer=(v.get("answer") or {}).get("text"),
            )
            for k, v in pl["questions"].items()
        ],
        "rounds": [
            {k: r.get(k) for k in ("n", "kind", "outcome", "review_run", "candidate_revision")}
            for r in pl["rounds"]
        ],
        "reviews": reviews,
        "review_files": sorted(p.relative_to(ctx.bundle.path).as_posix() for p in rdir.glob("*.md"))
        if rdir.is_dir()
        else [],
    }


# ----------------------------------------------------------- human actions


def authorize(bundle: Bundle, actor: str, evidence: str, revoke: bool = False) -> dict:
    _human(actor, "review authorization")

    def mut(state):
        pl = _planning(state)
        pl["review_authorization"] = None if revoke else {"actor": actor, "evidence": evidence, "at": L.now()}
        pl["decisions"].append(
            {
                "action": "revoke" if revoke else "authorize",
                "actor": actor,
                "evidence": evidence,
                "at": L.now(),
            }
        )
        return {"review_authorization": pl["review_authorization"]}

    _, out = bundle.ledger().transact(
        mut, event=f"review authorization {'revoked' if revoke else 'recorded'} by {actor}"
    )
    return out


def extend(bundle: Bundle, actor: str, rounds: int, evidence: str) -> dict:
    _human(actor, "extending the revision budget")
    if rounds < 1:
        raise MomoError("config-invalid", "--rounds must be at least 1")

    def mut(state):
        pl = _planning(state)
        pl["extensions"] = pl.get("extensions", 0) + rounds
        pl["extension_log"].append({"rounds": rounds, "actor": actor, "evidence": evidence, "at": L.now()})
        started = None
        if pl["status"] == "revision-exhausted" and remaining_rounds(pl) > 0:
            ctx = _R()._ctx_in_txn(bundle, state, 5)
            pl["status"] = "active"
            started = new_round(ctx, state, "revision")
        return {"remaining_revision_rounds": remaining_rounds(pl), "started": started}

    _, out = bundle.ledger().transact(mut, event=f"revision budget extended by {rounds} ({actor})")
    return out


def revise(bundle: Bundle, actor: str, evidence: str) -> dict:
    """Human-started revision round after rejection, a stop, cancellation or a failed round."""
    _human(actor, "starting a revision round")

    def mut(state):
        # F1: refuse before building a context on a possibly mixed definition or mutating anything
        L.require_no_publication(state, "starting a revision round")
        R = _R()
        pl = _planning(state)
        ctx = R._ctx_in_txn(bundle, state, 5)
        if state.get("locked_digest") or ctx.approval["state"] == "current":
            raise MomoError(
                "already-approved", "the definition is approved or locked; amend with a successor"
            )
        run = _latest_run(state)
        if pl["status"] == "active":
            if run is None or run["status"] != "active" or R.classify_run(ctx, run)["result"] != "failed":
                raise MomoError("planning-active", "the current round is still running; cancel it first")
            run["status"] = "cancelled"
            pl["rounds"][-1].update(outcome="failed", finished_at=L.now())
        elif pl["status"] == "revision-exhausted":
            raise MomoError(
                "revision-budget-exhausted", "no revision rounds remain; `momotron plan extend` first"
            )
        elif pl["status"] not in REVISABLE:
            raise MomoError("not-revisable", f"planning is {pl['status']}")
        if remaining_rounds(pl) <= 0:
            raise MomoError(
                "revision-budget-exhausted", "no revision rounds remain; `momotron plan extend` first"
            )
        pl["decisions"].append(
            {
                "action": "revise",
                "actor": actor,
                "evidence": evidence,
                "at": L.now(),
                "from_status": pl["status"],
            }
        )
        pl["status"] = "active"
        return {"run": new_round(ctx, state, "revision"), "remaining_revision_rounds": remaining_rounds(pl)}

    _, out = bundle.ledger().transact(mut, event=f"revision round started by {actor}")
    return out


def cancel(bundle: Bundle, actor: str, evidence: str) -> dict:
    _human(actor, "cancelling planning")

    def mut(state):
        L.require_no_publication(state, "cancelling planning")  # F1: before any change
        pl = _planning(state)
        if pl["status"] != "active":
            raise MomoError("not-active", f"planning is {pl['status']}")
        run = _latest_run(state)
        abandoned = []
        if run is not None and run["status"] == "active":
            for n in run["nodes"].values():
                for aid in n["attempts"]:
                    a = state["attempts"][aid]
                    if a["state"] in ("running", "submitted"):
                        a["state"] = "abandoned"
                        abandoned.append(aid)
                if n["state"] in ("running", "awaiting-decision"):
                    n["state"] = "cancelled"
            run["status"] = "cancelled"
            pl["rounds"][-1].update(outcome="cancelled", finished_at=L.now())
        # A review bound to this lifecycle (started for one of its planning attempts) is part of
        # it: cancel it so its gates and results can no longer approve or advance anything. A
        # standalone review (no planning attempt) is a separate human action and is untouched.
        lifecycle_attempts = {
            aid
            for r in pl["rounds"]
            for aid in (
                a for n in state["runs"].get(r["run"], {"nodes": {}})["nodes"].values() for a in n["attempts"]
            )
        }
        reviews = []
        for rr in state["runs"].values():
            if rr["kind"] != "review" or rr["status"] != "active":
                continue
            if rr.get("planning_attempt") not in lifecycle_attempts:
                continue
            for n in rr["nodes"].values():
                for aid in n["attempts"]:
                    a = state["attempts"][aid]
                    if a["state"] in ("running", "submitted"):
                        a["state"] = "abandoned"
                        abandoned.append(aid)
                if n["state"] in ("pending", "running", "awaiting-decision", "blocked"):
                    n["state"] = "cancelled"
            rr["status"] = "cancelled"
            rr["finished_at"] = L.now()
            rr["cancelled_by"] = {"actor": actor, "reason": "planning cancelled"}
            reviews.append(rr["id"])
        questions = []
        for qid, q in (pl.get("questions") or {}).items():
            if q["status"] == "open" and q["attempt"] in lifecycle_attempts:
                q["status"] = "cancelled"
                questions.append(qid)
        pl["status"] = "cancelled"
        pl["decisions"].append(
            {
                "action": "cancel",
                "actor": actor,
                "evidence": evidence,
                "at": L.now(),
                "cancelled_reviews": reviews,
                "cancelled_questions": questions,
            }
        )
        return {"abandoned": abandoned, "cancelled_reviews": reviews, "cancelled_questions": questions}

    _, out = bundle.ledger().transact(mut, event=f"planning cancelled by {actor}")
    return out


def adopt(bundle: Bundle, actor: str, evidence: str) -> dict:
    """Record a manual definition edit as the next candidate revision (explicit, human)."""
    _human(actor, "adopting a manual edit")
    # F1: a mixed definition left by an interrupted publication is never adopted; checked before
    # validation (which reads that definition) and again inside the transaction.
    L.require_no_publication(bundle.ledger().read(), "adopting a manual edit")
    v = bundle.validate()
    if not v["valid"]:
        raise MomoError(
            "bundle-invalid", "; ".join(p["message"] for p in v["problems"]), problems=v["problems"]
        )

    def mut(state):
        L.require_no_publication(state, "adopting a manual edit")
        pl = _planning(state)
        ctx = _R()._ctx_in_txn(bundle, state, 5)
        if state.get("locked_digest") or ctx.approval["state"] == "current":
            raise MomoError("already-approved", "the definition is approved or locked")
        if ctx.digest == pl["candidate"]["digest"]:
            return {"unchanged": True, "candidate": pl["candidate"]}
        cand = {
            "revision": pl["candidate"]["revision"] + 1,
            "digest": ctx.digest,
            "at": L.now(),
            "source": "adopted",
            "actor": actor,
            "evidence": evidence,
        }
        pl["candidate"] = cand
        pl["candidate_history"].append(cand)
        return {"candidate": cand}

    _, out = bundle.ledger().transact(mut, event=f"manual edit adopted by {actor}")
    return out


def status_view(bundle: Bundle, state: dict) -> dict | None:
    pl = state.get("planning")
    if not pl:
        return None
    try:
        wf = bundle.workflow_digest()
    except MomoError:
        wf = None
    try:
        disk = bundle.definition_digest()
    except MomoError:
        disk = None
    run = _latest_run(state)
    return {
        "status": pl["status"],
        "planning_process": pl["planning_process"],
        "revision_process": pl["revision_process"],
        "workflow_digest": pl["workflow_digest"],
        "workflow_intact": wf == pl["workflow_digest"],
        "round": len(pl["rounds"]),
        "current_run": run["id"] if run else None,
        "rounds": [
            {k: r.get(k) for k in ("n", "kind", "run", "outcome", "review_run", "candidate_revision")}
            for r in pl["rounds"]
        ],
        "remaining_revision_rounds": remaining_rounds(pl),
        "candidate": pl["candidate"],
        "candidate_revisions": len(pl["candidate_history"]),
        "candidate_matches_disk": disk == pl["candidate"]["digest"],
        "publication_pending": pl.get("publication") is not None,
        "review_authorization": pl.get("review_authorization"),
        "open_questions": [
            dict(id=k, node=v["node"], text=v["text"])
            for k, v in pl["questions"].items()
            if v["status"] == "open"
        ],
        "wait_reason": WAIT_REASONS.get(pl["status"]),
    }


def ensure_params(params: Any) -> dict:
    if params is None:
        return {}
    if not isinstance(params, dict):
        raise MomoError("param-invalid", "planning parameters must be a JSON object")
    return params
