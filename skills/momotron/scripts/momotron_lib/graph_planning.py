# Copyright (c) 2026 James Dixson (dixson3). MIT License.
"""Foreground planning and validation of a graph plan (momotron-graph-runtime: ``planning``).

The calling (foreground) session owns authoring and discussion; Momotron hands it one packet at a
time and records what comes back. Everything durable is
in the run store, so a new process (or a restarted controller) continues where the last stopped.

Graph model (all in the run's single store; definitions pinned in ``inputs/`` at run start):

* ``planning`` mount (issue app): the epic ``planning#planning`` owns validation. Each validated
  plan revision is a node labelled ``momotron-revision`` (digest, file, number, parent, the
  dispositions it gave to earlier findings). Intervention requests are nodes labelled
  ``momotron-intervention``.
* ``plan-validation``: ``validate`` is invoked (``Pim.invoke``, hook ``validation``) for the epic;
  its ``rounds`` occurrence owns a bounded series of ``round`` runs (``Pim.repeat``, ADR 0018; the
  bound is ``:repeat {:max_rounds N :independent true}`` in the EDN). Each round binds one plan
  digest: an independent reviewer and red-team (separate packets; the red-team never sees the
  reviewer's output), the bundled ``findings-check`` tool (every finding has a subject, a
  severity and a disposition) and a gateway (accept | revise | exception).
* ``plan-research`` / ``plan-experiment``: invoked with a revision node as owner (hook
  ``research[:name]`` / ``experiment[:name]``); their published outputs become files under
  ``runs/<id>/artifacts/`` with sha256 digests, referenced from the revision node (``ref add``).

Rules: a round routes accept when both reviews accept and no open finding is ``blocking``. The
open ``nonblocking`` findings of an accepted round are notes: they read as ``deferred`` and are
written under the owning run (``revisions/<digest>.notes.json``) for the executor, with
no plan edit or further round. A revise verdict needs a new revision (``revise``), which must give
every open finding a disposition (fixed, rejected, deferred); the next round runs both reviews on
the new digest. A
result for an older digest is refused (``stale-subject``). When the series exhausts, an
intervention request (request id, generation = validation attempt, reason, subject digest) is
persisted in the graph before anything waits on it; ``answer`` must name the current generation
(``stale-generation`` otherwise) and ``extend`` starts the next validation attempt
(``invoke --retry``) with a fresh round budget. Tool and gateway steps progress automatically.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

from . import graph_layout as G
from . import graph_rewrites as rewrites
from . import graph_secrets as secrets
from . import graph_tools as T
from . import ledger as L
from . import pim_backend as PB
from .errors import MomoError

VALIDATION, RESEARCH, EXPERIMENT = "plan-validation", "plan-research", "plan-experiment"
OWNER = "planning#planning"
PLAN = "planning"  # the invocation plan: the planning mount
OBSERVER, MOMOTRON = "observer", "momotron"
ROLE_ACTORS = {"review": "reviewer", "red-team": "red-team"}
REVISION_LABEL, INTERVENTION_LABEL = "momotron-revision", "momotron-intervention"
RESOLVED = ("fixed", "rejected", "deferred")
NOTE_TEXT = "nonblocking finding of an accepted round, kept as a note with the accepted revision"
EXEC_HOOKS = (
    "decision",
    "exhausted",
    "okf-tree",
    "okf-review",
    "okf-reconcile",
)  # intervention hooks owned by graph_execute
MAX_STEPS = 200


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def _local(element: str) -> str:
    return element.rsplit("/", 1)[-1]


def _require_outputs(outs: dict[str, dict | None], name: str, where: str) -> dict:
    """The accepted outputs of step ``name``; a step with no accepted attempt is refused
    (``outputs-missing``) instead of being read as None."""
    got = outs.get(name)
    if got is None:
        raise MomoError("outputs-missing", f"{where}: step {name!r} has no accepted outputs")
    return got


def _accepted_outputs(occ: dict) -> dict | None:
    for a in reversed(occ.get("attempts") or []):
        if a.get("status") == "succeeded":
            return a.get("outputs") or {}
    return None


def _latest_accepted(rows: list[dict], element: str) -> tuple[dict, dict]:
    """Return the latest matching occurrence with nonempty accepted outputs."""
    return next(
        (row, outputs)
        for row in reversed(rows)
        if row["element"] == element and (outputs := _accepted_outputs(row))
    )


class Planner:
    """The foreground planning loop of one graph run (store handle from ``open_store``)."""

    sync_workspace: Path
    control_generation: int | None = None
    check_effect: Callable[[G.Run], None] | None = None

    def __init__(self, run: G.Run, pim: Any, store: Any):
        from .observer_control import capture_generation

        self.run, self.pim, self.store = run, pim, store
        self.control_generation = capture_generation(run, read_only=True)
        self.research_workspace = run.plan.project_root
        self._handles: dict[str, Any] = {}
        base = T.Dispatcher(run, pim, store, workspace=run.path, claimant=OBSERVER)
        self.manifest = base.manifest
        if "planning" not in self.manifest:
            raise MomoError(
                "planning-unavailable", f"run {run.run_id} was created without planning definitions"
            )
        self.pns = self.manifest["planning"]["namespace"]

    # -- pim access --------------------------------------------------------------------

    def _h(self, namespace: str) -> Any:
        """One handle per namespace for every actor (writes name their actor with ``by``): each
        open handle holds memory in the store owner, and too many exhaust its buffer pool."""
        if namespace not in self._handles:
            self._handles[namespace] = self._call(
                "open",
                PB.store_handle,
                self.pim,
                self.store.store_uri,
                namespace,
                actor=MOMOTRON,
                cwd=self.run.plan.state_base,
                source=self.store,
            )
        return self._handles[namespace]

    def _call(self, op: str, fn, *args, **kwargs) -> Any:
        if check := getattr(self, "check_effect", None):
            check(self.run)
        try:
            return fn(*args, **kwargs)
        except self.pim.PimError as e:
            raise T.attempt_error(e, op) from None

    def _ns(self, pid: str) -> str:
        return self.manifest["processes"][pid]["namespace"]

    def _disp(self, actor: str, workspace: Path | None = None, params: dict | None = None) -> T.Dispatcher:
        d = T.Dispatcher(
            self.run,
            self.pim,
            self.store,
            workspace=workspace or self.run.path,
            claimant=actor,
            params=params,
            handles=self._handles,  # one handle per namespace for every actor (writes pass by=)
        )
        d.planner = self
        return d

    def _nodes(self, label: str) -> list[dict]:
        h = self._h(self.pns)
        return self._call("node-list", h.node_list, {"label": [label]})["nodes"]

    # -- revisions ---------------------------------------------------------------------

    def revisions(self) -> list[dict]:
        out = [{"id": n["id"], **(n.get("props") or {})} for n in self._nodes(REVISION_LABEL)]
        return sorted(out, key=lambda r: int(r.get("n", 0)))

    def latest(self) -> dict:
        revs = self.revisions()
        if not revs:
            v = self.run.plan.validate(self.run.inputs_dir / G.PLAN_FILE)
            return self._register(v, 1, None, {})
        return revs[-1]

    def _register(self, v: G.Validated, n: int, parent: str | None, dispositions: dict) -> dict:
        props = {
            "title": f"Plan revision {n}",
            "n": n,
            "digest": v.digest,
            "source_sha256": v.source_sha256,
            "file": f"file:revisions/{v.digest}.edn",
            "parent": parent,
            "dispositions": dispositions,
        }
        h = self._h(self.pns)
        node = self._call(
            "node-create",
            h.node_create,
            {
                "kind": "task",
                "by": OBSERVER,
                "label": [REVISION_LABEL],
                "prop": [f"{k}={json.dumps(v_)}" for k, v_ in props.items()],
            },
        )["node"]
        return {"id": node["id"], **props}

    def revise(self, dispositions: dict, source: Path | None = None) -> dict:
        """Snapshot an edited plan as the next revision (``plan.edn`` by default). Every open
        finding of the current revision needs a disposition: ``fixed``, ``rejected`` or
        ``deferred`` (a string, or ``{"disposition", "note"}``)."""
        secrets.refuse_input("plan-revise", dispositions=dispositions)
        cur = self.latest()
        v = self.run.plan.validate(source)
        if v.digest == cur["digest"]:
            raise MomoError(
                "revision-unchanged", f"the plan still has digest {v.digest}; edit it before revising"
            )
        open_ = [
            f for f in self.findings() if f["disposition"] == "open" and f["subject_digest"] == cur["digest"]
        ]
        recorded: dict[str, dict] = {}
        problems = []
        for f in open_:
            d = dispositions.get(f["id"])
            d = {"disposition": d} if isinstance(d, str) else (d or {})
            if d.get("disposition") not in RESOLVED:
                problems.append(f"{f['id']}: needs a disposition ({', '.join(RESOLVED)})")
                continue
            recorded[f["id"]] = {
                "disposition": d["disposition"],
                "note": d.get("note"),
                "raised_in": cur["digest"],
            }
        unknown = sorted(set(dispositions) - {f["id"] for f in open_})
        problems += [f"{k}: not an open finding of revision {cur['n']}" for k in unknown]
        if problems:
            raise MomoError(
                "dispositions-invalid", "every open finding needs a disposition", problems=problems
            )
        rev = self._register(v, int(cur["n"]) + 1, cur["digest"], recorded)
        return {"result": "ok", "revision": rev}

    # -- the foreground loop -----------------------------------------------------------

    @PB.read_scope()
    def next(self) -> dict:
        """The next thing the foreground must do: a packet (``work-ready``), an intervention
        (``blocked-human``) or a terminal state (``completed``)."""
        self.latest()
        for iv in self.interventions():
            # execution requests (decision gates, exhausted work) pause execution, not planning
            if iv["status"] == "open" and iv.get("hook") not in EXEC_HOOKS:
                return {"result": "blocked-human", "intervention": iv, "hint": "momotron graph answer"}
        for owner_rev, inv in self._aux_invocations():
            out = self._advance_aux(owner_rev, inv)
            if out:
                return out
        return self._validation_next()

    def _validation_invocations(self) -> list[dict]:
        """Every validation attempt of the planning epic, oldest first; the invocation attempt
        (``invoke --retry`` after an exhausted series) is the intervention generation."""
        h = self._h(self._ns(VALIDATION))
        invs = self._call("invocations", h.invocations, OWNER, owner_namespace=self.pns)["invocations"]
        out = []
        for i in invs:
            if i["binding"]["hook"] != "validation":
                continue
            out.append({"run": i["run"], "binding": i["binding"]})
        seen = {i["run"] for i in out}
        for run in self._guard_history_runs():  # earlier generations, from the guard history
            if run["run"] not in seen:
                binding = self._call("caller", h.invocation_caller, run["run"])["binding"]
                if binding and binding.get("hook") == "validation":
                    out.append({"run": run["run"], "binding": binding})
                    seen.add(run["run"])
        return sorted(
            out, key=lambda i: (int(i["binding"].get("generation") or 1), int(i["binding"]["attempt"]))
        )

    def _guard_history_runs(self) -> list[dict]:
        gs = self._call("guard-show", self._h(self.pns).guard_show, self._owner_id())
        if not gs.get("guarded"):
            return []
        return [r for hk in gs.get("hooks") or [] for r in hk.get("runs") or [] if r.get("run")]

    def _validation_invocation(self) -> dict | None:
        invs = self._validation_invocations()
        return invs[-1] if invs else None

    def _owner_id(self) -> str:
        label = f"pim-alias:{OWNER}"
        for n in self._call("node-list", self._h(self.pns).node_list)["nodes"]:
            if label in (n.get("labels") or []):
                return n["id"]
        raise MomoError("planning-unavailable", f"no {OWNER} node in the run store")

    def _owner_generation(self) -> int:
        gs = self._call("guard-show", self._h(self.pns).guard_show, self._owner_id())
        return int(gs.get("generation") or 1) if gs.get("guarded") else 1

    def _next_generation(self) -> int:
        """A revision after an accepted series starts a new validation generation: the planning
        epic is guarded with the sealed hook `validation`, closed (its accepted validation
        satisfies the guard) and reopened, which advances pim's hook generation; the new
        generation is sealed and validated afresh. Each step is re-checked, so a crash midway
        resumes."""
        ph, oid = self._h(self.pns), self._owner_id()
        gs = self._call("guard-show", ph.guard_show, oid)
        if not gs.get("guarded"):
            gs = self._call("guard-enable", ph.guard_enable, oid, by=MOMOTRON)
        if not gs.get("sealed"):
            gs = self._call("guard-seal", ph.guard_seal, oid, ["validation"], plan=PLAN, by=MOMOTRON)
        node = self._call("node-show", ph.node_show, {"id": oid})["node"]
        if node.get("effective_status") != "closed" and gs.get("closable"):
            self._call("node-close", ph.node_close, {"id": oid, "by": MOMOTRON})
            node = self._call("node-show", ph.node_show, {"id": oid})["node"]
        if node.get("effective_status") == "closed":
            self._call("node-reopen", ph.node_reopen, {"id": oid, "by": MOMOTRON})
        gs = self._call("guard-show", ph.guard_show, oid)
        if not gs.get("sealed"):
            self._call("guard-seal", ph.guard_seal, oid, ["validation"], plan=PLAN, by=MOMOTRON)
        return int(gs["generation"])

    def _invoke_validation(self, retry_of: int | None = None, generation: int | None = None) -> dict:
        h = self._h(self._ns(VALIDATION))
        kw: dict[str, Any] = {"owner": OWNER, "owner_namespace": self.pns, "hook": "validation", "plan": PLAN}
        kw["generation"] = generation or self._owner_generation()
        if retry_of is not None:
            kw.update(retry=True, expect_attempt=retry_of + 1)
        r = self._call("invoke", h.invoke, f"{VALIDATION}#validate", by=OBSERVER, **kw)
        return {"run": r["run"], "binding": r["binding"]}

    def validated_subject(self) -> str | None:
        """The plan digest the latest validation attempt accepted, if it succeeded (read-only)."""
        inv = self._validation_invocation()
        if inv is None:
            return None
        out = self._call("run-outcome", self._h(self._ns(VALIDATION)).run_outcome, inv["run"])
        return out["outputs"]["subject"]["value"] if out["outcome"] == "succeeded" else None

    def _validation_next(self) -> dict:
        for _ in range(MAX_STEPS):
            inv = self._validation_invocation() or self._invoke_validation()
            vrun, gen = inv["run"], int(inv["binding"]["attempt"])
            vh = self._h(self._ns(VALIDATION))
            outcome = self._call("run-outcome", vh.run_outcome, vrun)
            subject = self.latest()["digest"]
            if outcome["outcome"] == "succeeded":
                if outcome["outputs"]["subject"]["value"] != subject:
                    # revised after acceptance: validate the new revision in a new generation
                    self._invoke_validation(generation=self._next_generation())
                    continue
                notes = self.notes(subject)
                return {
                    "result": "completed",
                    "state": "validated",
                    "subject": outcome["outputs"]["subject"]["value"],
                    "notes": notes["notes"],
                    "notes_file": notes["file"],
                    "latest": subject,
                    "validation_run": vrun,
                    "generation": gen,
                }
            if outcome["terminal"]:
                iv = self._intervention_for(vrun)
                if iv is None:
                    iv = self._raise_intervention(
                        vrun, gen, outcome.get("reason") or outcome["outcome"], subject
                    )
                if iv["status"] == "open":
                    return {"result": "blocked-human", "intervention": iv, "hint": "momotron graph answer"}
                if iv.get("action") == "stop":
                    return {"result": "failed", "state": "stopped", "intervention": iv}
                self._invoke_validation(retry_of=gen)  # answered `extend`, retry not yet made
                continue
            pr = T.ProcRun(VALIDATION, vrun, self._ns(VALIDATION))
            d = self._disp(OBSERVER)
            rounds_occ = next(o for o in d.show(pr)["occurrences"] if _local(o["element"]) == "rounds")
            if rounds_occ["status"] in ("pending", "ready") or not rounds_occ.get("attempts"):
                d.claim(pr, rounds_occ["occurrence"])
            owner = f"{vrun}:{rounds_occ['element']}"
            try:
                series = self._call(
                    "repeat",
                    vh.repeat,
                    f"{VALIDATION}#round",
                    owner=owner,
                    hook="round",
                    subject=subject,
                    by=OBSERVER,
                )
            except MomoError as e:
                if "revision_required" in (e.detail.get("pim") or {}).get("message", ""):
                    return self._revision_request(subject)
                raise
            if series["status"] != "open":
                continue  # accepted or exhausted: the validation run has settled
            out = self._advance(T.ProcRun(VALIDATION, series["current"], self._ns(VALIDATION)), subject)
            if out:
                return out
        raise MomoError("planning-stuck", "planning made no progress")  # pragma: no cover

    def _revision_request(self, subject: str) -> dict:
        open_ = [f for f in self.findings() if f["disposition"] == "open" and f["subject_digest"] == subject]
        return {
            "result": "work-ready",
            "kind": "revision",
            "subject": subject,
            "plan_file": str(self.run.plan.plan_file),
            "findings": open_,
            "instructions": "Edit plan.edn to address the findings, then run `momotron graph plan-revise` "
            "with a disposition (fixed, rejected, deferred) for every finding id.",
        }

    # -- stepping a process run --------------------------------------------------------

    def _advance(self, pr: T.ProcRun, subject: str | None = None, context: dict | None = None) -> dict | None:
        """Progress tool and gateway steps automatically; return the packet of the next agent step
        (re-handing a claimed one), or None once the run has no work left."""
        for _ in range(MAX_STEPS):
            d = self._disp(MOMOTRON)
            show = d.show(pr)
            running = [
                o
                for o in show["occurrences"]
                if o.get("kind") == "task" and o.get("status") == "running" and o.get("attempts")
            ]
            for o in running:
                row = d.row(pr, o["occurrence"])
                actor = self._actor(_local(o["element"]))
                ad = self._disp(actor)
                step = ad.resolve(pr, row)
                if step.kind == "agent":
                    return self._handout(ad, pr, step, o["attempts"][-1]["attempt"], subject, context)
            acts = d.actionable(pr)
            if not acts:
                return None
            row = acts[0]
            if row.get("kind") != "task":  # a gateway: pim routes on the previous outputs
                d.claim(pr, row["occurrence"])
                self._call(
                    "run-complete",
                    d._h(pr.namespace).run,
                    "run",
                    {"op": "complete", "target": row["occurrence"]},
                    by=MOMOTRON,
                )
                continue
            local = _local(row["element"])
            ad = self._disp(self._actor(local), **self._tool_env(pr, local, show, context))
            step = ad.resolve(pr, row)
            if step.kind == "tool":
                ad.dispatch_tool(pr, row)
                continue
            attempt = ad.claim(pr, step.occurrence)["attempt"]
            return self._handout(ad, pr, step, attempt, subject, context)
        raise MomoError("planning-stuck", f"run {pr.run} made no progress")  # pragma: no cover

    @staticmethod
    def _actor(local: str) -> str:
        return ROLE_ACTORS.get(local, "agent")

    def _tool_env(self, pr: T.ProcRun, local: str, show: dict, context: dict | None) -> dict:
        """Workspace and parameters of a tool step (empty for agent steps)."""
        if pr.pid == VALIDATION and local == "check":
            rel = self._write_findings(pr, show)
            return {"params": {"findings": rel}}
        if pr.pid == EXPERIMENT and local == "measure":
            hyp = _require_outputs(
                {_local(o["element"]): _accepted_outputs(o) for o in show["occurrences"]},
                "hypothesis",
                f"experiment run {pr.run}",
            )
            ws = self._aux_dir(EXPERIMENT, pr.run) / "workspace"
            params = (context or {}).get("params") or {}
            return {
                "workspace": ws,
                "params": {"input": params.get("input", "input.txt"), "pattern": hyp["pattern"]},
            }
        return {}

    def _handout(
        self, d: T.Dispatcher, pr, step, attempt: str, subject: str | None, context: dict | None
    ) -> dict:
        packet = self._packet(d, pr, step, attempt, subject, context)
        return {
            "result": "work-ready",
            "kind": pr.pid.removeprefix("plan-") + ":" + _local(step.element),
            "attempt": attempt,
            "packet_path": str(d.attempt_dir(attempt) / "packet.json"),
            "packet": packet,
        }

    def _packet(
        self, d: T.Dispatcher, pr, step, attempt: str, subject: str | None, context: dict | None
    ) -> dict:
        """The authoritative packet, rebuilt from pim and the pinned inputs (packet.json is only
        the handoff copy)."""
        packet = d.agent_packet(step, attempt)
        packet["control_generation"] = self.control_generation
        packet["pid"] = pr.pid
        packet["actor"] = d.claimant
        if pr.pid == VALIDATION:
            rev = next(r for r in self.revisions() if r["digest"] == subject)
            plan_file = self.run.plan.revisions_dir / f"{subject}.edn"
            packet["subject"] = {
                "digest": subject,
                "revision": rev["n"],
                "file": rev["file"],
                "plan": plan_file.read_text(encoding="utf-8"),
            }
            packet["round"] = pr.run  # nothing from other reviews of this round
        else:
            show = d.show(pr)
            params = (context or {}).get("params") or {}
            packet["question"] = params.get("question")
            if pr.pid == RESEARCH and _local(step.element) == "retrieve" and params.get("okf"):
                from . import okf_research

                packet["okf"] = okf_research.retrieval(self.run, self.research_workspace, params)
            packet["upstream"] = {
                _local(o["element"]): _accepted_outputs(o)
                for o in show["occurrences"]
                if o.get("kind") == "task" and _accepted_outputs(o) is not None
            }
            if pr.pid == EXPERIMENT and "measure" in packet["upstream"]:
                packet["observations"] = packet["upstream"]["measure"]
            packet["revision"] = (context or {}).get("revision")
        T._write_json(d.attempt_dir(attempt) / "packet.json", packet)
        return packet

    @PB.read_scope()
    def research_read(self, attempt: str, member: str) -> dict:
        from . import okf_research

        dispatcher = self._disp(self._actor("retrieve"))
        for revision, invocation in self._aux_invocations():
            key = invocation["binding"]["definition"]["process_key"]
            if not key.startswith(RESEARCH + "#"):
                continue
            pr = T.ProcRun(RESEARCH, invocation["run"], self._ns(RESEARCH))
            for occ in dispatcher.show(pr)["occurrences"]:
                if occ.get("status") != "running" or _local(occ["element"]) != "retrieve":
                    continue
                if attempt not in [item["attempt"] for item in occ.get("attempts") or []]:
                    continue
                dispatcher.require_current(pr, occ["occurrence"], attempt)
                if revision["id"] != self.latest()["id"]:
                    raise MomoError("stale-subject", "Research belongs to an older revision")
                context = self._aux_context(RESEARCH, pr.run)
                if not context["params"].get("okf"):
                    raise MomoError("okf-unbound", "This retrieval has no OKF source")
                from . import okf_citations

                params = context["params"]
                response = okf_research.read_member(self.research_workspace, params, member)
                data = okf_research.verify(self.run, self.research_workspace, params)
                if data["reports"]["okf-scan"]["verdict"] == "manual" or any(
                    candidate["path"] == member for candidate in data["candidates"]
                ):
                    response["okf"] = okf_citations.citation(self.run, data, member, response)
                return response
        raise MomoError("unknown-attempt", "An active OKF retrieval attempt is required")

    @PB.read_scope()
    def submit(self, attempt: str, result: Any) -> dict:
        """Record the foreground's result for an agent packet. A validation result for a digest
        that is no longer the latest revision is refused (``stale-subject``)."""
        f = self.run.path / "attempts" / attempt / "packet.json"
        handed = rewrites.live_packet(self.run, f)
        if handed is None:
            raise MomoError("unknown-attempt", f"no packet was handed out for attempt {attempt}")
        pid = handed.get("pid")
        if pid not in (VALIDATION, RESEARCH, EXPERIMENT):
            raise MomoError("unknown-attempt", f"attempt {attempt} is not a planning step")
        pr = T.ProcRun(pid, handed["process_run"], self._ns(pid))
        d = self._disp(self._actor(_local(handed["element"])))
        occ = d.occurrence(pr, handed["occurrence"])
        step = d.resolve(pr, d.row(pr, occ["occurrence"]))
        subject = context = None
        if pid == VALIDATION:
            subject = handed["subject"]["digest"]
            latest = self.latest()["digest"]
            if subject != latest:
                raise MomoError(
                    "stale-subject",
                    f"the review was for plan digest {subject}, but the latest revision is {latest}",
                    subject=subject,
                    latest=latest,
                )
        else:
            context = self._aux_context(pid, pr.run)
        from .observer_control import check_generation

        if occ.get("status") not in ("succeeded", "failed"):
            check_generation(
                self.run, handed.get("control_generation", 1 if self.run.meta.get("control_version") else 0)
            )
            check_generation(self.run, self.control_generation)
            packet = self._packet(d, pr, step, attempt, subject, context)
        else:
            # Immutable replay must not rewrite the original handoff with a new generation.
            packet = handed
        if (
            pid == RESEARCH
            and context is not None
            and context["params"].get("okf")
            and isinstance(result, dict)
            and result.get("status") == "succeeded"
        ):
            from . import okf_citations

            local = _local(step.element)
            if local in ("retrieve", "publish"):
                prior = packet["upstream"]["retrieve"]["sources"] if local == "publish" else None
                okf_citations.validate(
                    self.run,
                    self.research_workspace,
                    context["params"],
                    (result.get("outputs") or {}).get("sources"),
                    prior,
                )
        out = d.submit_agent(step, packet, result)
        if pid != VALIDATION:
            self._attach_if_done(pid, pr.run)
        return {"result": "ok", **out}

    # -- findings and rounds -----------------------------------------------------------

    def _series(self) -> list[dict]:
        """Every validation attempt with its round series."""
        h = self._h(self._ns(VALIDATION))
        out = []
        for inv in self._validation_invocations():
            vrun = inv["run"]
            owner = f"{vrun}:{VALIDATION}#validate/rounds"
            try:
                series = self._call("rounds", h.rounds, owner, hook="round")
            except MomoError as e:  # only a series pim does not have yet; a store error propagates
                if (e.detail.get("pim") or {}).get("code") != "not_found":
                    raise
                series = {"status": "not-started", "rounds": []}
            # after **series: pim's rounds reply has its own `generation` (the owner's)
            out.append(
                {
                    **series,
                    "owner_generation": series.get("generation"),
                    "generation": inv["binding"]["attempt"],
                    "hook_generation": int(inv["binding"].get("generation") or 1),
                    "run": vrun,
                }
            )
        return out

    def findings(self) -> list[dict]:
        """Every finding raised by a review of any round, with its current disposition."""
        resolved: dict[str, tuple[dict, dict]] = {}
        for rev in self.revisions():
            for fid, disp in (rev.get("dispositions") or {}).items():
                resolved[fid] = (disp, rev)
        out = []
        h = self._h(self._ns(VALIDATION))
        for s in self._series():
            for rnd in s.get("rounds") or []:
                show = self._call("run-show", h.run, "run", {"op": "show", "target": rnd["run"]})
                for o in show["occurrences"]:
                    role = _local(o["element"])
                    if role not in ROLE_ACTORS:
                        continue
                    outputs = _accepted_outputs(o) or {}
                    for i, f in enumerate(outputs.get("findings") or [], 1):
                        f = f if isinstance(f, dict) else {"text": str(f)}
                        fid = f"g{s['generation']}-r{rnd['iteration']}-{role}-{i}"
                        disp, rev = resolved.get(fid, ({"disposition": f.get("disposition")}, None))
                        if (
                            rev is None
                            and disp.get("disposition") == "open"
                            and f.get("severity") == "nonblocking"
                            and rnd.get("verdict") == "accept"
                        ):
                            disp = {"disposition": "deferred", "note": NOTE_TEXT, "noted": True}
                        out.append(
                            {
                                "id": fid,
                                "role": role,
                                "generation": s["generation"],
                                "round": rnd["iteration"],
                                "round_run": rnd["run"],
                                "subject_digest": rnd.get("subject"),
                                "subject": f.get("subject"),
                                "severity": f.get("severity"),
                                "text": f.get("text"),
                                "disposition": disp.get("disposition"),
                                "note": disp.get("note"),
                                "noted": bool(disp.get("noted")),
                                "resolved_in": None
                                if rev is None
                                else {"revision": rev["n"], "digest": rev["digest"]},
                            }
                        )
        return out

    def notes(
        self, digest: str | None = None, findings: list[dict] | None = None, *, write: bool = True
    ) -> dict:
        """The nonblocking findings kept as notes with an accepted revision (the validated one by
        default), written to ``revisions/<digest>.notes.json`` inside the run unless ``write`` is false."""
        digest = digest or self.validated_subject()
        if digest is None:
            return {"subject": None, "file": None, "notes": []}
        rows = [
            {k: f.get(k) for k in ("id", "role", "round", "subject", "severity", "text")}
            for f in (self.findings() if findings is None else findings)
            if f.get("noted") and f["subject_digest"] == digest
        ]
        path = self.run.notes_file(digest)
        if not write and not path.is_file() and not rows and self.validated_subject() != digest:
            legacy = self._legacy_notes(digest)
            if legacy is not None:
                path, rows = legacy
        body = (json.dumps({"subject": digest, "notes": rows}, indent=1, sort_keys=True) + "\n").encode()
        if write and (not path.is_file() or path.read_bytes() != body):
            L.atomic_write(path, body)
        return {"subject": digest, "file": str(path) if path.is_file() else None, "notes": rows}

    @staticmethod
    def _read_notes(path: Path, digest: str) -> list[dict] | None:
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if isinstance(doc, dict) and doc.get("subject") == digest and isinstance(doc.get("notes"), list):
            return doc["notes"]
        return None

    def _legacy_notes(self, digest: str) -> tuple[Path, list[dict]] | None:
        if self.run.historical:
            path = G.state_path(self.run.plan.revisions_dir, Path(f"{digest}.notes.json"), file=True)
            rows = self._read_notes(path, digest)
            if rows is not None:
                return path, rows
        return None

    def revision_notes(self) -> list[dict]:
        """Read this run's notes or reconstruct them from its accepted reviews."""
        digest = self.latest()["digest"]
        rows = self._read_notes(self.run.notes_file(digest), digest)
        if rows is not None:
            return rows
        if self.validated_subject() == digest:
            return self.notes(digest, write=not self.run.historical)["notes"]
        legacy = self._legacy_notes(digest)
        return [] if legacy is None else legacy[1]

    def _write_findings(self, pr: T.ProcRun, show: dict) -> str:
        reviews = []
        for o in show["occurrences"]:
            role = _local(o["element"])
            if role in ROLE_ACTORS:
                outputs = _accepted_outputs(o) or {}
                reviews.append(
                    {"role": role, "verdict": outputs.get("verdict"), "findings": outputs.get("findings")}
                )
        rel = f"artifacts/rounds/{pr.run[:16]}/findings.json"
        doc = {"round": pr.run, "reviews": sorted(reviews, key=lambda r: r["role"])}
        L.atomic_write(self.run.path / rel, (json.dumps(doc, indent=1, sort_keys=True) + "\n").encode())
        return rel

    @PB.read_scope()
    def status(self) -> dict:
        revs = self.revisions() or [self.latest()]
        findings = self.findings()
        validated = self.validated_subject()
        return {
            "result": "ok",
            "run_id": self.run.run_id,
            "revisions": [
                {k: r.get(k) for k in ("n", "digest", "parent", "dispositions", "file")} for r in revs
            ],
            "validation": [
                {
                    "generation": s["generation"],
                    "hook_generation": s.get("hook_generation"),
                    "run": s["run"],
                    "status": s.get("status"),
                    "max_rounds": s.get("max_rounds"),
                    "rounds": [
                        {
                            "iteration": r.get("iteration"),
                            "subject": r.get("subject"),
                            "verdict": r.get("verdict"),
                            "outcome": r.get("outcome"),
                            "decision": (r.get("decision") or {}).get("decision"),
                        }
                        for r in s.get("rounds") or []
                    ],
                }
                for s in self._series()
            ],
            "findings": findings,
            "notes": self.notes(validated, findings, write=False) if validated else None,
            "interventions": self.interventions(),
        }

    # -- interventions -----------------------------------------------------------------

    def interventions(self) -> list[dict]:
        out = [
            {"id": n["id"], **(n.get("props") or {}), "status": (n.get("props") or {}).get("request_status")}
            for n in self._nodes(INTERVENTION_LABEL)
        ]
        keep = (
            "id",
            "request_id",
            "generation",
            "hook",
            "run",
            "reason",
            "subject",
            "status",
            "options",
            "owner",
        )
        keep += ("action", "answered_by", "note")
        extras = ("okf_binding", "review_path", "report_path")
        return sorted(
            (
                {k: iv.get(k) for k in (keep + extras if iv.get("hook") in EXEC_HOOKS[2:] else keep)}
                for iv in out
            ),
            key=lambda iv: (iv["generation"], iv["request_id"]),
        )

    def _intervention_for(self, vrun: str) -> dict | None:
        rid = _sha(f"validation:{vrun}")[:16]
        return next((iv for iv in self.interventions() if iv["request_id"] == rid), None)

    def _raise_intervention(self, vrun: str, gen: int, reason: str, subject: str) -> dict:
        return self.raise_request(
            f"validation:{vrun}",
            hook="validation",
            generation=gen,
            reason=reason,
            subject=subject,
            options=["extend", "stop"],
            title=f"Validation exhausted (attempt {gen})",
            run=vrun,
        )

    def raise_request(
        self,
        key: str,
        *,
        hook: str,
        generation: int,
        reason: str,
        subject: str,
        options: list[str],
        title: str,
        **extra: Any,
    ) -> dict:
        """Persist an intervention request in the graph (before anything waits on it). The
        request id derives from ``key``; raising the same key again returns the existing one."""
        rid = _sha(key)[:16]
        have = next((iv for iv in self.interventions() if iv["request_id"] == rid), None)
        if have:
            return have
        props = {
            "title": title,
            "request_id": rid,
            "generation": generation,
            "hook": hook,
            "reason": secrets.scan_text(reason)[0],
            "subject": subject,
            "request_status": "open",  # `status` is the issue app's own field
            "options": options,
            **extra,
        }
        h = self._h(self.pns)
        self._call(
            "node-create",
            h.node_create,
            {
                "kind": "task",
                "by": MOMOTRON,
                "label": [INTERVENTION_LABEL],
                "prop": [f"{k}={json.dumps(v)}" for k, v in props.items()],
            },
        )
        return next(iv for iv in self.interventions() if iv["request_id"] == rid)

    def answer(
        self, request_id: str, generation: int, action: str, actor: str, note: str | None = None
    ) -> dict:
        """Record the first human answer for a request and generation."""
        secrets.refuse_input("answer", note=note, actor=actor)
        with (self.run.path / ".intervention-answer.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            from .graph_execute import _controller_lock, _recheck
            from .observer_control import check_generation

            with _controller_lock(self.run):
                check_generation(self.run, self.control_generation)
                _recheck(self.run)
                return self._answer(request_id, generation, action, actor, note)

    def _answer(self, request_id: str, generation: int, action: str, actor: str, note: str | None) -> dict:
        iv = next((i for i in self.interventions() if i["request_id"] == request_id), None)
        if iv is None:
            raise MomoError("unknown-intervention", f"no intervention request {request_id}")
        if iv["status"] != "open":
            raise MomoError(
                "intervention-answered", f"request {request_id} was already answered ({iv['action']})"
            )
        if int(generation) != int(iv["generation"]):
            raise MomoError(
                "stale-generation",
                f"request {request_id} is at generation {iv['generation']}, not {generation}",
                generation=iv["generation"],
            )
        if action not in (iv.get("options") or []):
            raise MomoError("usage", f"action must be one of {iv.get('options')}")
        if not actor or actor in (OBSERVER, MOMOTRON, "agent", *ROLE_ACTORS.values()):
            raise MomoError("usage", "answer with the human operator's name as --actor")
        h = self._h(self.pns)
        sets = {"request_status": "answered", "action": action, "answered_by": actor, "note": note}
        if iv["hook"] in EXEC_HOOKS[2:]:
            from . import okf_review

            okf_review.seal_answer(self, iv, sets)
        self._call(
            "node-update",
            h.node_update,
            {
                "id": iv["id"],
                "by": actor,
                "set": [f"{k}={json.dumps(v)}" for k, v in sets.items()],
                "status": "closed",
            },
        )
        out: dict[str, Any] = {"result": "ok", "request_id": request_id, "action": action}
        if action == "extend" and iv.get("hook") == "validation":
            out["validation"] = self._invoke_validation(retry_of=int(iv["generation"]))
        return out

    # -- research and experiments ------------------------------------------------------

    def _aux_dir(self, pid: str, run: str) -> Path:
        kind = "research" if pid == RESEARCH else "experiments"
        return self.run.path / "artifacts" / kind / run[:16]

    def research(
        self,
        question: str,
        name: str | None = None,
        *,
        okf_root=None,
        okf_validation=None,
        okf_strict=False,
        okf_now=None,
        workspace=None,
    ) -> dict:
        from . import okf_research

        if okf_root is None and (okf_validation is not None or okf_strict or okf_now is not None):
            raise MomoError("usage", "OKF settings require --okf-root")
        secrets.refuse_input("research", question=question, name=name)
        rev = self.latest()
        hook = f"research.{name}" if name else "research"
        params: dict = {"question": question}
        previous = next(
            (
                inv["binding"]["params"]
                for owner, inv in self._aux_invocations()
                if owner["id"] == rev["id"] and inv["binding"]["hook"] == hook
            ),
            None,
        )
        if okf_root is None:
            if previous and "okf" in previous:
                raise MomoError("okf-conflict", "Use a different research name for a different source")
            return self._invoke_aux(RESEARCH, "research", name, params, revision=rev)
        if okf_validation not in (None, "optional", "required") or type(okf_strict) is not bool:
            raise MomoError("usage", "Invalid OKF validation settings")
        secrets.refuse_input("research", root=okf_root)
        old = (previous or {}).get("okf", {})
        settings = dict(
            root=okf_root,
            validation=okf_validation or "optional",
            strict=okf_strict,
            now=old.get("now") if old and okf_now is None else okf_research.instant(okf_now),
        )
        ws = Path(workspace or self.research_workspace).resolve()
        self.research_workspace = ws
        if previous:
            if previous["question"] != question or any(old.get(k) != v for k, v in settings.items()):
                raise MomoError("okf-conflict", "Use a different research name for changed settings")
            reports = okf_research.verify(self.run, ws, previous)["reports"]
            params = previous
        else:
            params["okf"], reports = okf_research.prepare(
                self._disp(OBSERVER, ws), settings, rev["digest"], hook
            )
        out = self._invoke_aux(RESEARCH, "research", name, params, revision=rev)
        return dict(out, okf=params["okf"], reports=reports)

    def experiment(self, question: str, input_text: str, name: str | None = None) -> dict:
        out = self._invoke_aux(EXPERIMENT, "experiment", name, {"question": question, "input": "input.txt"})
        ws = self._aux_dir(EXPERIMENT, out["run"]) / "workspace"
        ws.mkdir(parents=True, exist_ok=True)
        if not (ws / "input.txt").exists():
            L.atomic_write(ws / "input.txt", input_text.encode())
        return out

    def _invoke_aux(self, pid: str, hook: str, name: str | None, params: dict, *, revision=None) -> dict:
        secrets.refuse_input(hook, question=params["question"], name=name)
        rev = revision or self.latest()
        h = self._h(self._ns(pid))
        r = self._call(
            "invoke",
            h.invoke,
            f"{pid}#{'research' if pid == RESEARCH else 'experiment'}",
            owner=rev["id"],
            owner_namespace=self.pns,
            hook=(f"research.{name}" if pid == RESEARCH else f"{hook}:{name}") if name else hook,
            plan=PLAN,
            params=params,
            by=OBSERVER,
        )
        return {
            "result": "ok",
            "run": r["run"],
            "status": r["status"],
            "revision": rev["digest"],
            "hook": hook,
        }

    def _aux_invocations(self) -> list[tuple[dict, dict]]:
        out = []
        for rev in self.revisions():
            for pid in (RESEARCH, EXPERIMENT):
                h = self._h(self._ns(pid))
                invs = self._call("invocations", h.invocations, rev["id"], owner_namespace=self.pns)[
                    "invocations"
                ]
                out += [
                    (rev, i) for i in invs if i["binding"]["definition"]["process_key"].startswith(pid + "#")
                ]
        return out

    def _aux_context(self, pid: str, run: str) -> dict:
        h = self._h(self._ns(pid))
        binding = self._call("caller", h.invocation_caller, run)["binding"] or {}
        rev = next((r for r in self.revisions() if r["id"] == binding.get("owner")), None)
        if pid == RESEARCH and (binding.get("params") or {}).get("okf"):
            from . import okf_research

            okf_research.verify(self.run, self.research_workspace, binding["params"])
        return {
            "params": binding.get("params") or {},
            "revision": rev and rev["digest"],
            "hook": binding.get("hook"),
        }

    def _advance_aux(self, rev: dict, inv: dict) -> dict | None:
        pid = inv["binding"]["definition"]["process_key"].split("#", 1)[0]
        h = self._h(self._ns(pid))
        if self._call("run-outcome", h.run_outcome, inv["run"])["terminal"]:
            self._attach_if_done(pid, inv["run"])
            return None
        pr = T.ProcRun(pid, inv["run"], self._ns(pid))
        out = self._advance(pr, None, self._aux_context(pid, inv["run"]))
        if out is None:
            self._attach_if_done(pid, inv["run"])
        return out

    def _attach_if_done(self, pid: str, run: str) -> list[dict]:
        """Publish a succeeded research/experiment run's outputs as artifacts with digests and
        reference them from the plan revision that invoked it (idempotent)."""
        h = self._h(self._ns(pid))
        if self._call("run-outcome", h.run_outcome, run)["outcome"] != "succeeded":
            return []
        ctx = self._aux_context(pid, run)
        rev = next(r for r in self.revisions() if r["digest"] == ctx["revision"])
        show = self._call("run-show", h.run, "run", {"op": "show", "target": run})
        outs = {
            _local(o["element"]): _accepted_outputs(o) for o in show["occurrences"] if o.get("kind") == "task"
        }
        adir = self._aux_dir(pid, run)
        files: dict[str, bytes] = {}
        where = f"{pid} run {run}"
        if pid == RESEARCH:
            publish = _require_outputs(outs, "publish", where)
            if ctx["params"].get("okf"):
                from . import okf_citations

                okf_citations.validate(
                    self.run,
                    self.research_workspace,
                    ctx["params"],
                    publish["sources"],
                    _require_outputs(outs, "retrieve", where)["sources"],
                )
            files["report.md"] = publish["report"].encode()
            files["sources.json"] = (json.dumps(publish["sources"], indent=1, sort_keys=True) + "\n").encode()
        else:
            m = next(o for o in show["occurrences"] if _local(o["element"]) == "measure")
            tool_attempt = m["attempts"][-1]["attempt"]
            ev = json.loads((self.run.path / "attempts" / tool_attempt / "attempt.json").read_text())
            obs = {
                "question": ctx["params"].get("question"),
                "hypothesis": _require_outputs(outs, "hypothesis", where),
                "inputs": {"input.txt": T.sha256_file(adir / "workspace" / "input.txt")},
                "tool": {k: ev["result"][k] for k in ("tool", "version", "script_sha256", "args")},
                "observations": _require_outputs(outs, "measure", where),
                "interpretation": _require_outputs(outs, "interpret", where),
                "supported": _require_outputs(outs, "interpret", where)["supported"],
            }
            files["observations.json"] = (json.dumps(obs, indent=1, sort_keys=True) + "\n").encode()
        ph = self._h(self.pns)
        have = {
            r.get("target") for r in self._call("ref-list", ph.ref_list, {"node": rev["id"]}).get("refs", [])
        }
        entries = []
        for name, data in sorted(files.items()):
            f = adir / name
            if not f.exists():
                L.atomic_write(f, data)
            digest = rewrites.evidence_digest(self.run.path, f)
            if ctx["params"].get("okf") and (f.is_symlink() or digest != T.sha256_bytes(data)):
                raise MomoError("okf-artifact-drift", "Published research differs from accepted outputs")
            reference = self.run.plan.reference(f)
            target = f"{reference}#sha256={digest}"
            if target not in have:
                self._call(
                    "ref-add",
                    ph.ref_add,
                    {
                        "node": rev["id"],
                        "kind": "path",
                        "target": target,
                        "role": f"{ctx['hook']}:{run}",
                        "by": MOMOTRON,
                    },
                )
            entries.append({"file": reference.removeprefix("file:"), "sha256": digest, "target": target})
        return entries

    def provenance(self) -> dict:
        """Each plan revision with its research/experiment runs and verified artifact references."""
        indexed = rewrites.indexed_rewrites(self.run.path)
        out = []
        ph = self._h(self.pns)
        for rev in self.revisions():
            refs = self._call("ref-list", ph.ref_list, {"node": rev["id"]}).get("refs", [])
            evidence = []
            for r in refs:
                target = r.get("target") or ""
                if not target.startswith("file:") or "#sha256=" not in target:
                    continue
                rel, digest = target[5:].split("#sha256=", 1)
                f = self.run.plan.resolve(f"file:{rel}")
                actual = T.sha256_file(f) if f.is_file() else None
                changed = actual != digest and indexed.get(f) == (digest, actual)
                hook, _, run = (r.get("role") or "").partition(":")
                if ":" in run:  # hook carried a name: "research:name:<run>"
                    name, run = run.rsplit(":", 1)
                    hook = f"{hook}:{name}"
                evidence.append(
                    {
                        "hook": hook,
                        "run": run,
                        "file": rel,
                        "sha256": digest,
                        "verified": actual == digest or changed,
                        **({"rewritten": True} if changed else {}),
                    }
                )
            runs = [
                {
                    "hook": i["binding"]["hook"],
                    "run": i["run"],
                    "process": i["binding"]["definition"]["process_key"],
                }
                for owner_rev, i in self._aux_invocations()
                if owner_rev["id"] == rev["id"]
            ]
            out.append({"revision": rev["n"], "digest": rev["digest"], "runs": runs, "evidence": evidence})
        return {"result": "ok", "revisions": out}
