# Copyright (c) 2026 James Dixson (dixson3). MIT License.
"""Guidance resolution into opt-in completion hooks (momotron-graph-runtime: ``policy``).

Inputs
------
* **Project guidance**: a policy file (default ``<project>/.momotron/policy.json``)::

      {"schema": "momotron-policy/1",
       "rules": [{"id": "adr-epics", "hook": "adr-sync", "strength": "should", "scope": "repo",
                  "text": "Sync ADRs at every epic boundary", "rationale": "…",
                  "select": {"kind": "epic", "alias": ["e1"], "prop": {"user_facing": true}},
                  "params": {"index": "docs/adr/README.md", "adr_dir": "docs/adr"}}]}

* **Explicit plan selections**: an owner's ``:hooks {:adr-sync "include" :docs-sync "exclude"}``
  prop in the plan revision.

Resolution (during planning, against the latest plan revision)
--------------------------------------------------------------
Each rule's selector expands to concrete owners (plan nodes by ``kind``, ``alias``, ``prop``).
``must`` always includes; a plan ``exclude`` of a ``must`` hook is a conflict, reported to the
foreground as a persisted intervention. ``should`` includes unless the plan excludes it; ``may``
includes only when the plan includes it. A plan ``include`` with no rule includes the hook with
level ``plan``. Every decision — included or omitted — records the rule, level, the guidance
source (path, sha256, git revision), the plan selection and the reason. The guidance is
snapshotted into the run store as a ``guidance``-app mount (one per policy digest, rules labelled
``strength:*`` / ``scope:*``) and the resolution is a ``momotron-policy`` node beside the plan
revisions (policy generation ``n``, plan digest, policy digest, decisions, conflicts).

Sealing (before executing)
--------------------------
Only the latest resolution of the latest, validated plan revision can be sealed (``stale-seal``
otherwise), with no open policy conflict. For every owner: ``guard enable`` and ``guard seal`` its
hook set (or ``--none``) for its current hook generation and the plan mount (ADR 0019); the
sealed record adds each hook's definition digest and inputs digest. A different set for a sealed
generation is refused by pim (``already_sealed``).

Hooks
-----
``run_hook`` invokes the sealed hook process for its owner (``Pim.invoke``: plan, owner, hook,
generation; ``digest`` = the sealed definition digest; ``params`` = the sealed inputs), only after
the owner's children are closed, retrying (``--retry --expect-attempt``) after an attempt that
ended without success. Agent steps go to the supplied agent; tool steps run the bundled tools
in the given workspace. On success the evidence (decision, affected paths and digests, checks)
is published under ``runs/<id>/artifacts/hooks/`` and referenced from the owner. ``close`` closes
an owner; pim refuses a guarded close with ``close_guarded`` while a sealed hook is not satisfied.
"""

from __future__ import annotations

import hashlib
import json
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

from . import graph_layout as G
from . import graph_paths as paths
from . import graph_planning as P
from . import graph_rewrites as rewrites
from . import graph_secrets as secrets
from . import graph_tools as T
from . import ledger as L
from .errors import MomoError

POLICY_FILE = Path(".momotron") / "policy.json"
POLICY_SCHEMA = "momotron-policy/1"
POLICY_LABEL = "momotron-policy"
GUIDANCE_NS = "guidance"
HOOKS = {"adr-sync": "plan-adr-sync", "docs-sync": "plan-docs-sync"}
STRENGTHS = ("must", "should", "may")
SELECTIONS = ("include", "exclude")
GATE_POINTS = ("start", "close")
MOUNT_LABEL = "momotron-mount"


def _canon(obj: Any) -> str:
    return hashlib.sha256(T.canonical(obj)).hexdigest()


def _edn_str(s: str) -> str:
    return json.dumps(s, ensure_ascii=False)


FORMAT_TIMEOUT = 30  # seconds per formatter entry; a formatter runs under the 60 s controller lease
FORMAT_TIMEOUT_MAX = 50


def format_problems(entries: Any) -> list[str]:
    """Problems of the policy's ``format`` key: a list of ``{match, command[, timeout]}``."""
    if entries is None:
        return []
    if not isinstance(entries, list):
        return ["format: expected a list of {match, command} entries"]
    problems = []
    for i, e in enumerate(entries):
        where = f"format[{i}]"
        if not isinstance(e, dict):
            problems.append(f"{where}: expected an object with match and command")
            continue
        for key in ("match", "command"):
            v = e.get(key)
            if not isinstance(v, list) or not v or not all(isinstance(x, str) and x for x in v):
                problems.append(f"{where}.{key}: expected a non-empty list of strings")
        t = e.get("timeout", FORMAT_TIMEOUT)
        if isinstance(t, bool) or not isinstance(t, (int, float)) or not 0 < t <= FORMAT_TIMEOUT_MAX:
            problems.append(f"{where}.timeout: expected seconds above 0 and at most {FORMAT_TIMEOUT_MAX}")
        unknown = sorted(set(e) - {"match", "command", "timeout"})
        if unknown:
            problems.append(f"{where}: unknown keys {unknown}")
    return problems


class Policy:
    """Policy resolution, sealing and hook runs of one graph run (shares the planner's handles)."""

    def __init__(self, planner: P.Planner):
        self.pl = planner
        self.run = planner.run
        self.pim = planner.pim
        self.plan_ns = self.run.meta["plan"]["namespace"]

    @property
    def source_bases(self) -> dict[str, Path]:
        return {"project": self.run.plan.project_root, "home": Path.home().resolve()}

    # -- guidance snapshot -------------------------------------------------------------

    def load(self, path: Path | None = None) -> tuple[dict, dict]:
        """The policy document and its source identity (path, sha256, git revision)."""
        bases = self.source_bases
        f = Path(path) if path else bases["project"] / POLICY_FILE
        absolute = f.resolve()
        source = paths.record_path(absolute, bases)
        if source == str(absolute):
            source = str(f)
        if not f.is_file():
            return {"schema": POLICY_SCHEMA, "rules": []}, {
                "source": source,
                "sha256": None,
                "revision": None,
            }
        try:
            doc = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise MomoError("policy-invalid", f"cannot read policy {f}: {exc}") from exc
        if not isinstance(doc, dict):
            raise MomoError("policy-invalid", f"{f}: expected a JSON object")
        if doc.get("schema") != POLICY_SCHEMA:
            raise MomoError("policy-invalid", f"{f}: unknown schema {doc.get('schema')!r}")
        problems = []
        for i, r in enumerate(doc.get("rules") or []):
            where = f"rules[{i}]"
            if not r.get("id") or r.get("hook") not in HOOKS or r.get("strength") not in STRENGTHS:
                problems.append(
                    f"{where}: needs id, hook ({', '.join(HOOKS)}) and strength (must/should/may)"
                )
        for i, g in enumerate(doc.get("gates") or []):
            if not g.get("id") or g.get("at", "start") not in GATE_POINTS:
                problems.append(f"gates[{i}]: needs id and at ({', '.join(GATE_POINTS)})")
        problems += format_problems(doc.get("format"))
        if problems:
            raise MomoError("policy-invalid", f"{f}: invalid rules", problems=problems)
        ident = G._guidance_entry(f, None)
        return doc, {"source": source, "sha256": ident["sha256"], "revision": ident["revision"]}

    def snapshot(self, doc: dict, source: dict) -> dict:
        """Mount the rules as a guidance-app definition (one mount per policy digest) with their
        source identity, revision and rationale; label strength and scope."""
        if not doc.get("rules"):
            return {"mount": None, "rules": []}
        name = f"guidance-{source['sha256'][:12]}"
        f = G.state_path(
            self.run.path, Path("artifacts/policy") / f"{source['sha256'][:16]}.guidance.edn", file=True
        )
        lines = [
            f'(pim {{:format :pim/document :version 1 :role :definition :id "{name}"}}',
            f"  (namespace {GUIDANCE_NS} {{:app guidance}}",
        ]
        for r in doc["rules"]:
            props = {
                "text": r.get("text") or f"{r['hook']} for {json.dumps(r.get('select') or {})}",
                "rule_id": r["id"],
                "hook": r["hook"],
                "strength": r["strength"],
                "scope": r.get("scope", "repo"),
                "selector": json.dumps(r.get("select") or {}, sort_keys=True),
                "source": source["source"],
                "sha256": source["sha256"],
                "revision": source["revision"] or "",
                "rationale": r.get("rationale") or "",
            }
            body = " ".join(f":{k} {_edn_str(str(v))}" for k, v in props.items())
            alias = "r-" + "".join(c if c.isalnum() or c in "-_." else "-" for c in r["id"])[:60]
            lines.append(f"    (rule {alias} {{{body}}})")
        lines[-1] += "))"
        if not f.exists():
            L.atomic_write(f, ("\n".join(lines) + "\n").encode())
        store = self.pl.store
        mounts = {m["name"] for m in store.graph_mounts()["mounts"]}
        reference = self.run.plan.reference(f)
        m = self.pl._call("graph-mount", store.graph_mount, {"file": reference, "as": name})
        if name not in mounts:  # label once, at the first mount
            gh = self.pl._h(GUIDANCE_NS)
            for n, r in zip(
                sorted(m["nodes"], key=lambda n: n["alias"]),
                sorted(doc["rules"], key=lambda r: "r-" + r["id"]),
                strict=False,
            ):
                for lb in (f"strength:{r['strength']}", f"scope:{r.get('scope', 'repo')}"):
                    self.pl._call("label-add", gh.label_add, {"id": n["id"], "label": lb, "by": P.MOMOTRON})
        return {"mount": name, "mount_sha256": m["sha256"], "rules": [n["id"] for n in m["nodes"]]}

    # -- resolution --------------------------------------------------------------------

    def _plan_nodes(self, digest: str) -> list[dict]:
        """Nodes (alias, kind, props) of a plan revision, read through pim's own instantiation."""
        rev = self.run.plan.revisions_dir / f"{digest}.edn"
        with tempfile.TemporaryDirectory() as td:
            inst = Path(td) / "rev.inst.edn"
            self.pim.doc_instantiate(str(rev), str(inst))
            shown = self.pim.doc_show(str(inst))
            out = []
            for n in shown["nodes"]:
                props = self.pim.doc_show(str(inst), n["alias"])["node"].get("props") or {}
                out.append({"alias": n["alias"], "kind": n["kind"], "props": props})
        return out

    def _resolution_identity(self, record: dict) -> tuple:
        bases = self.source_bases

        def normalize(entry: dict) -> dict:
            source = entry.get("source")
            if not isinstance(source, dict) or not source.get("source"):
                return entry
            name = source["source"]
            path = Path(name)
            normalized = paths.record_path(path.resolve(), bases) if path.is_absolute() else name
            return {**entry, "source": {**source, "source": normalized}}

        return (
            record["revision"],
            record["policy_sha256"],
            [normalize(entry) for entry in record.get("decisions") or []],
            [normalize(entry) for entry in record.get("gates") or []],
        )

    @staticmethod
    def _matches(sel: dict, node: dict) -> bool:
        if sel.get("kind") and node["kind"] != sel["kind"]:
            return False
        alias = sel.get("alias")
        if alias:  # one alias or a list of aliases, matched exactly (never by substring)
            if node["alias"] not in ([alias] if isinstance(alias, str) else list(alias)):
                return False
        return all(node["props"].get(k) == v for k, v in (sel.get("prop") or {}).items())

    def resolve(self, path: Path | None = None) -> dict:
        """Resolve guidance and plan selections for the latest plan revision; persist the
        decisions (and raise an intervention for each conflict with a ``must`` rule)."""
        doc, source = self.load(path)
        secrets.refuse_input("policy-resolve", policy=doc, source=source)
        rev = self.pl.latest()
        nodes = [n for n in self._plan_nodes(rev["digest"]) if n["kind"] in ("epic", "task")]
        decisions: list[dict] = []
        conflicts: list[dict] = []
        for node in nodes:
            selections = node["props"].get("hooks") or {}
            for hook in HOOKS:
                plan_sel = selections.get(hook)
                rules = [
                    r
                    for r in doc.get("rules") or []
                    if r["hook"] == hook and self._matches(r.get("select") or {}, node)
                ]
                rule = min(rules, key=lambda r: STRENGTHS.index(r["strength"])) if rules else None
                d = {
                    "owner": node["alias"],
                    "kind": node["kind"],
                    "hook": hook,
                    "plan_selection": plan_sel,
                    "rule": rule and rule["id"],
                    "level": rule["strength"] if rule else ("plan" if plan_sel == "include" else None),
                    "source": source if rule else None,
                    "params": (rule or {}).get("params") or {},
                }
                if plan_sel not in (None, *SELECTIONS):
                    raise MomoError(
                        "policy-invalid", f"{node['alias']}: hooks.{hook} must be include or exclude"
                    )
                if rule and rule["strength"] == "must":
                    d["included"] = True
                    d["reason"] = f"must rule {rule['id']}"
                    if plan_sel == "exclude":
                        d["reason"] += " (conflicts with the plan's exclude)"
                        conflicts.append({"owner": node["alias"], "hook": hook, "rule": rule["id"]})
                elif rule and rule["strength"] == "should":
                    d["included"] = plan_sel != "exclude"
                    d["reason"] = (
                        f"plan excludes it, overriding should rule {rule['id']}"
                        if plan_sel == "exclude"
                        else f"should rule {rule['id']}"
                        + (" (plan includes it)" if plan_sel == "include" else "")
                    )
                elif rule:  # may
                    d["included"] = plan_sel == "include"
                    d["reason"] = (
                        f"plan includes optional (may) rule {rule['id']}"
                        if d["included"]
                        else f"may rule {rule['id']} not selected by the plan"
                    )
                elif plan_sel == "include":
                    d["included"], d["reason"] = True, "explicit plan selection (no rule)"
                elif plan_sel == "exclude":
                    d["included"], d["reason"] = False, "plan excludes it (no rule)"
                else:
                    continue  # nothing applies: not a decision
                decisions.append(d)
        gates = [
            self._plan_gate(node, rev["digest"]) for node in nodes if "decision-gate" in node["props"]
        ] + [
            {
                "gate": g["id"],
                "owner": node["alias"],
                "at": g.get("at", "start"),
                "question": g.get("question") or f"Approve {node['alias']}?",
                "options": g.get("options") or ["approve", "reject"],
                "source": source,
            }
            for g in doc.get("gates") or []
            for node in nodes
            if self._matches(g.get("select") or {}, node)
        ]
        missing = [
            f"{d['owner']}: hooks.{d['hook']} is included by the plan, but no policy rule supplies its "
            f"required params {need}"
            for d in decisions
            if d["included"] and d["rule"] is None
            for need in [[k for k in self._required_params(HOOKS[d["hook"]]) if k not in d["params"]]]
            if need
        ]
        if missing:
            raise MomoError(
                "hook-params-missing",
                "a plan-selected hook needs a policy rule with its params (add a rule, e.g. strength may)",
                problems=missing,
            )
        secrets.refuse_input("policy-resolve", decisions=decisions, gates=gates, conflicts=conflicts)
        snap = self.snapshot(doc, source)
        prior = self.resolutions()
        n = (prior[-1]["n"] + 1) if prior else 1
        record = {
            "title": f"Policy resolution {n}",
            "n": n,
            "revision": rev["digest"],
            "revision_n": rev["n"],
            "policy_sha256": source["sha256"],
            "guidance_mount": snap.get("mount"),
            "decisions": decisions,
            "conflicts": conflicts,
            "gates": gates,
            "sealed": None,
        }
        same = prior and self._resolution_identity(prior[-1]) == self._resolution_identity(record)
        if same:
            record = prior[-1]
        else:
            ph = self.pl._h(self.pl.pns)
            node = self.pl._call(
                "node-create",
                ph.node_create,
                {
                    "kind": "task",
                    "by": P.MOMOTRON,
                    "label": [POLICY_LABEL],
                    "prop": [f"{k}={json.dumps(v)}" for k, v in record.items()],
                },
            )["node"]
            record = {"id": node["id"], **record}
            L.atomic_write(
                self.run.path / "artifacts" / "policy" / f"resolution-{n}.json",
                (json.dumps(record, indent=1, sort_keys=True) + "\n").encode(),
            )
        ivs = [
            self.pl.raise_request(
                f"policy:{record['n']}:{c['owner']}:{c['hook']}",
                hook="policy",
                generation=record["n"],
                reason=f"plan excludes {c['hook']} on {c['owner']}, but must rule {c['rule']} requires it",
                subject=rev["digest"],
                options=["keep-must", "revise-plan"],
                title=f"Policy conflict: {c['hook']} on {c['owner']}",
                owner=c["owner"],
            )
            for c in record["conflicts"]
        ]
        return {"result": "blocked-human" if ivs else "ok", "resolution": record, "interventions": ivs}

    @staticmethod
    def _plan_gate(node: dict, digest: str) -> dict:
        props = node["props"]
        gate = props["decision-gate"]
        options = gate.get("options", ["approve", "reject"]) if isinstance(gate, dict) else None
        if (
            node["kind"] != "task"
            or not isinstance(options, list)
            or any(not isinstance(choice, str) or not choice for choice in options)
            or len(set(options)) != len(options)
            or "approve" not in options
            or "reject" not in options
            or ("question" in gate and not isinstance(gate["question"], str))
            or props.get("process")
        ):
            raise MomoError(
                "plan-gate-invalid",
                f"{node['alias']}: decision-gate requires a task without a process, "
                "a text question (if provided), and distinct options including approve and reject",
            )
        return {
            "gate": node["alias"],
            "owner": node["alias"],
            "at": "plan",
            "question": gate.get("question") or props["title"],
            "options": options,
            "source": {"revision": digest},
        }

    def _required_params(self, pid: str) -> list[str]:
        """The required parameters a pinned hook process declares."""
        h = self.pl._h(self.pl._ns(pid))
        for n in self.pl._call("node-list", h.node_list)["nodes"]:
            if n.get("kind") == "process":
                spec = (n.get("props") or {}).get("parameters") or {}
                return sorted(k for k, v in spec.items() if isinstance(v, dict) and v.get("required"))
        return []

    def resolutions(self) -> list[dict]:
        out = [{"id": n["id"], **(n.get("props") or {})} for n in self.pl._nodes(POLICY_LABEL)]
        return sorted(out, key=lambda r: int(r["n"]))

    def why(self) -> dict:
        """Every hook decision of the latest resolution: included and omitted, with reasons."""
        res = self.resolutions()
        if not res:
            raise MomoError(
                "policy-unresolved", "no policy resolution yet; run `momotron graph policy-resolve`"
            )
        r = res[-1]
        keep = ("owner", "hook", "level", "rule", "source", "plan_selection", "reason")
        return {
            "result": "ok",
            "resolution": r["n"],
            "revision": r["revision"],
            "policy_sha256": r["policy_sha256"],
            "included": [{k: d.get(k) for k in keep} for d in r["decisions"] if d["included"]],
            "omitted": [{k: d.get(k) for k in keep} for d in r["decisions"] if not d["included"]],
            "conflicts": r["conflicts"],
            "sealed": r.get("sealed"),
        }

    # -- sealing -----------------------------------------------------------------------

    # -- the executing plan mount ------------------------------------------------------

    def exec_mount(self) -> dict:
        """The plan mount this store executes: the run's pinned ``plan`` mount, or the latest
        validated revision mounted since (``mount_revision``)."""
        ms = sorted(
            ({"id": n["id"], **(n.get("props") or {})} for n in self.pl._nodes(MOUNT_LABEL)),
            key=lambda m: int(m["n"]),
        )
        if ms:
            return ms[-1]
        return {"name": G.PLAN_MOUNT, "digest": self.run.meta["plan"]["digest"], "n": 1}

    def mount_revision(self) -> dict:
        """Mount the latest validated plan revision for execution, under a new mount name
        (``plan-r<N>``; pim never rebinds a mount name to another digest, ADR 0015). Earlier
        mounts, their seals and runs stay readable; owners, seals and work move to the new mount.
        A revision that invokes a process not pinned at run start is refused."""
        rev = self.pl.latest()
        if self.pl.validated_subject() != rev["digest"]:
            raise MomoError("plan-not-validated", f"plan revision {rev['n']} has not passed validation")
        cur = self.exec_mount()
        if cur["digest"] == rev["digest"]:
            return {"result": "ok", "mount": cur, "existing": True}
        src = self.run.plan.revision(rev["digest"]).revision
        dest = G.state_path(self.run.inputs_dir, Path("revisions") / f"{rev['digest']}.edn", file=True)
        if not dest.exists():
            L.atomic_write(dest, src.read_bytes())
        missing = sorted(
            {
                p
                for n in self._plan_nodes(rev["digest"])
                if (p := (n["props"] or {}).get("process")) and p not in self.pl.manifest["processes"]
            }
        )
        if missing:
            raise MomoError("process-not-pinned", f"revision {rev['n']} invokes unpinned processes {missing}")
        name = f"{G.PLAN_MOUNT}-r{rev['n']}"
        reference = self.run.plan.reference(dest)
        m = self.pl._call("graph-mount", self.pl.store.graph_mount, {"file": reference, "as": name})
        if m["namespace"] != self.plan_ns:
            raise MomoError("plan-namespace-changed", f"revision {rev['n']} uses namespace {m['namespace']}")
        props = {
            "title": f"Execution mount {name}",
            "n": int(cur["n"]) + 1,
            "name": name,
            "digest": rev["digest"],
            "revision_n": rev["n"],
            "file": reference,
            "mount_sha256": m["sha256"],
            "previous": cur["name"],
        }
        ph = self.pl._h(self.pl.pns)
        self.pl._call(
            "node-create",
            ph.node_create,
            {
                "kind": "task",
                "by": P.MOMOTRON,
                "label": [MOUNT_LABEL],
                "prop": [f"{k}={json.dumps(v)}" for k, v in props.items()],
            },
        )
        return {"result": "ok", "mount": self.exec_mount(), "existing": False}

    def _owner_ids(self) -> dict[str, str]:
        mount = self.exec_mount()["name"]
        h = self.pl._h(self.plan_ns)
        out = {}
        for n in self.pl._call("node-list", h.node_list)["nodes"]:
            for lb in n.get("labels") or []:
                if lb.startswith(f"pim-alias:{mount}#"):
                    out[lb.split("#", 1)[1]] = n["id"]
        return out

    def seal(self, resolution: int | None = None) -> dict:
        res = self.resolutions()
        if not res:
            raise MomoError("policy-unresolved", "no policy resolution to seal")
        latest = res[-1]
        r = next((x for x in res if x["n"] == resolution), None) if resolution else latest
        if r is None:
            raise MomoError("usage", f"no policy resolution {resolution}")
        rev = self.pl.latest()
        if r["n"] != latest["n"] or r["revision"] != rev["digest"]:
            raise MomoError(
                "stale-seal",
                f"resolution {r['n']} (plan {r['revision'][:12]}) is not the latest resolution of the latest "
                f"revision (resolution {latest['n']}, plan {rev['digest'][:12]})",
                resolution=r["n"],
                latest=latest["n"],
            )
        if any(i["status"] == "open" and i["hook"] == "policy" for i in self.pl.interventions()):
            raise MomoError("policy-conflict", "answer the open policy conflict before sealing")
        if self.pl.validated_subject() != rev["digest"]:
            raise MomoError("plan-not-validated", f"plan revision {rev['n']} has not passed validation")
        mount = self.exec_mount()
        if mount["digest"] != rev["digest"]:
            raise MomoError(
                "plan-not-mounted",
                f"the run store executes another plan revision (mount {mount['name']}); "
                "mount the validated revision first (`momotron graph mount`)",
            )
        if r.get("sealed"):
            return {"result": "ok", "sealed": r["sealed"], "existing": True}
        ids = self._owner_ids()
        wh = self.pl._h(self.plan_ns)
        hooks_by_owner: dict[str, list[dict]] = {}
        for d in r["decisions"]:
            hooks_by_owner.setdefault(d["owner"], [])
            if d["included"]:
                hooks_by_owner[d["owner"]].append(d)
        sealed = []
        for owner in sorted(hooks_by_owner):
            if owner not in ids:
                raise MomoError("owner-missing", f"no plan node {owner!r} in the run store")
            oid = ids[owner]
            gs = self.pl._call("guard-show", wh.guard_show, oid)
            if not gs.get("guarded"):
                self.pl._call("guard-enable", wh.guard_enable, oid, by=P.MOMOTRON)
            hooks = sorted(d["hook"] for d in hooks_by_owner[owner])
            if hooks:
                gs = self.pl._call("guard-seal", wh.guard_seal, oid, hooks, plan=mount["name"], by=P.MOMOTRON)
            else:
                gs = self.pl._call(
                    "guard-seal", wh.guard_seal, oid, none=True, plan=mount["name"], by=P.MOMOTRON
                )
            for d in sorted(hooks_by_owner[owner], key=lambda d: d["hook"]):
                pid = HOOKS[d["hook"]]
                sealed.append(
                    {
                        "owner": owner,
                        "owner_id": oid,
                        "hook": d["hook"],
                        "process": pid,
                        "definition_sha256": self.pl.manifest["processes"][pid]["mount_sha256"],
                        "params": d["params"],
                        "inputs_sha256": _canon({"params": d["params"], "policy": r["policy_sha256"]}),
                        "generation": int(gs["generation"]),
                        "plan": mount["name"],
                    }
                )
            if not hooks:
                sealed.append(
                    {
                        "owner": owner,
                        "owner_id": oid,
                        "hook": None,
                        "generation": int(gs["generation"]),
                        "plan": mount["name"],
                    }
                )
        ph = self.pl._h(self.pl.pns)
        self.pl._call(
            "node-update",
            ph.node_update,
            {"id": r["id"], "by": P.MOMOTRON, "set": [f"sealed={json.dumps(sealed)}"]},
        )
        return {"result": "ok", "resolution": r["n"], "sealed": sealed}

    def _sealed(self, owner: str, hook: str) -> dict:
        for r in reversed(self.resolutions()):
            for s in r.get("sealed") or []:
                if s["owner"] == owner and s["hook"] == hook:
                    return s
        raise MomoError("hook-not-sealed", f"no sealed {hook!r} hook for {owner!r}")

    # -- hooks -------------------------------------------------------------------------

    def sealed_hooks(self, owner: str) -> list[dict]:
        """The hooks sealed for an owner by the latest sealed resolution (empty when none)."""
        for r in reversed(self.resolutions()):
            if r.get("sealed") is not None:
                return [x for x in r["sealed"] if x["owner"] == owner and x.get("hook")]
        return []

    def invoke_hook(self, owner: str, hook: str) -> tuple[dict, dict]:
        """Check and invoke one sealed hook for its owner: the owner's hook generation must still be
        the sealed one (``stale-seal``) and its children closed (``owner-not-finished``). The
        invocation is ensured (``Pim.invoke`` with the sealed definition digest and inputs); after an
        attempt that ended without success the next one is started with ``--retry
        --expect-attempt`` (safe to repeat after a lost acknowledgement). Returns (seal, invocation)."""
        s = self._sealed(owner, hook)
        wh = self.pl._h(self.plan_ns)
        gs = self.pl._call("guard-show", wh.guard_show, s["owner_id"])
        if int(gs["generation"]) != s["generation"]:
            raise MomoError(
                "stale-seal", f"{owner} is at hook generation {gs['generation']}, sealed {s['generation']}"
            )
        unfinished = [c["id"] for c in gs.get("children") or [] if not c.get("closed")]
        if unfinished:
            raise MomoError("owner-not-finished", f"{owner} has {len(unfinished)} open child(ren)")
        pid = s["process"]
        h = self.pl._h(self.pl._ns(pid))
        kw: dict[str, Any] = dict(
            owner=s["owner_id"],
            owner_namespace=self.plan_ns,
            hook=hook,
            plan=s["plan"],
            generation=s["generation"],
            params=s["params"],
            digest=s["definition_sha256"],
            by=P.MOMOTRON,
        )
        last = self.hook_invocation(s)
        if last and last["run_state"].get("terminal") and not last["run_state"].get("success"):
            kw.update(retry=True, expect_attempt=int(last["binding"]["attempt"]) + 1)
        elif last:
            return s, last
        process = f"{pid}#{pid.removeprefix('plan-')}"
        return s, self.pl._call("invoke", h.invoke, process, **kw)

    def hook_invocation(self, s: dict) -> dict | None:
        """The latest invocation attempt of a sealed hook at its sealed generation (read-only)."""
        h = self.pl._h(self.pl._ns(s["process"]))
        invs = self.pl._call("invocations", h.invocations, s["owner_id"], owner_namespace=self.plan_ns)
        prior = [
            i
            for i in invs["invocations"]
            if i["binding"]["hook"] == s["hook"]
            and int(i["binding"].get("generation") or 1) == s["generation"]
        ]
        return max(prior, key=lambda i: int(i["binding"]["attempt"])) if prior else None

    def hook_params(self, s: dict, show: dict) -> dict:
        """Tool parameters of a hook step: the sealed inputs plus the compare step's key/text."""
        upstream = {
            P._local(o["element"]): P._accepted_outputs(o)
            for o in show["occurrences"]
            if o.get("kind") == "task" and P._accepted_outputs(o) is not None
        }
        return {
            **s["params"],
            **{k: v for k, v in (upstream.get("compare") or {}).items() if k in ("key", "text")},
        }

    def finish_hook(self, s: dict, inv: dict) -> dict:
        """The outcome of a hook run; on success its evidence is published and referenced."""
        pid = s["process"]
        h = self.pl._h(self.pl._ns(pid))
        run = inv["run"]
        pr = T.ProcRun(pid, run, self.pl._ns(pid))
        outcome = self.pl._call("run-outcome", h.run_outcome, run)
        evidence = self._publish(s, pr, outcome) if outcome["outcome"] == "succeeded" else None
        return {
            "result": "ok" if evidence else ("failed" if outcome.get("terminal") else "running"),
            "owner": s["owner"],
            "hook": s["hook"],
            "run": run,
            "attempt": inv["binding"]["attempt"],
            "definition_sha256": inv["binding"]["definition"]["mount_sha256"],
            "outcome": outcome["outcome"],
            "reason": outcome.get("reason"),
            "evidence": evidence,
        }

    def run_hook(self, owner: str, hook: str, workspace: Path, agent: Callable[[dict], dict]) -> dict:
        """Invoke and drive one sealed hook for its owner with a supplied agent (the controller in
        ``graph_execute`` drives hooks through its worker session the same way). Returns the run,
        its outcome and the published evidence."""
        from . import graph_execute as X  # graph_execute builds on this module

        s, inv = self.invoke_hook(owner, hook)
        pr = T.ProcRun(s["process"], inv["run"], self.pl._ns(s["process"]))
        X.Driver(self.pl, Path(workspace), agent).drive(
            pr,
            params=lambda show: self.hook_params(s, show),
            extra={"owner": owner, "hook": hook, "params": {"run": s["params"], "task": {}}},
            agent_actor="hook-agent",
        )
        return self.finish_hook(s, inv)

    def _publish(self, s: dict, pr: T.ProcRun, outcome: dict) -> dict:
        d = self.pl._disp(P.MOMOTRON)
        show = d.show(pr)
        outs = {
            P._local(o["element"]): P._accepted_outputs(o)
            for o in show["occurrences"]
            if o.get("kind") == "task"
        }
        tools = {}
        for o in show["occurrences"]:
            loc = P._local(o["element"])
            if loc in ("update", "verify", "check") and o.get("attempts"):
                f = self.run.path / "attempts" / o["attempts"][-1]["attempt"] / "attempt.json"
                if f.is_file():
                    try:
                        ev = json.loads(f.read_text(encoding="utf-8"))
                    except (OSError, ValueError) as exc:
                        raise MomoError(
                            "hook-evidence-invalid", f"cannot read hook evidence {f}: {exc}"
                        ) from exc
                    tools[loc] = {
                        "tool": ev["result"]["tool"],
                        "outputs": ev["outputs"],
                        "paths": ev["paths"],
                        "result_sha256": ev["result_sha256"],
                        "status": ev["tool"].get("status"),
                    }
        affected = {}
        for t in tools.values():
            affected.update(t["paths"])
        doc = {
            "owner": s["owner"],
            "hook": s["hook"],
            "run": pr.run,
            "generation": s["generation"],
            "definition_sha256": s["definition_sha256"],
            "inputs_sha256": s["inputs_sha256"],
            "decision": (outs.get("compare") or {}).get("decision"),
            "route": (outs.get("compare") or {}).get("route"),
            "evidence": (outs.get("compare") or {}).get("evidence"),
            "tools": tools,
            "affected": dict(sorted(affected.items())),
            "outcome": outcome["outcome"],
        }
        f = self.run.path / "artifacts" / "hooks" / s["hook"] / s["owner"] / pr.run[:16] / "evidence.json"
        if not f.exists():
            L.atomic_write(f, (json.dumps(doc, indent=1, sort_keys=True) + "\n").encode())
        digest = rewrites.evidence_digest(self.run.path, f)
        target = f"{self.run.plan.reference(f)}#sha256={digest}"
        wh = self.pl._h(self.plan_ns)
        have = {
            r.get("target")
            for r in self.pl._call("ref-list", wh.ref_list, {"node": s["owner_id"]}).get("refs", [])
        }
        if target not in have:
            self.pl._call(
                "ref-add",
                wh.ref_add,
                {
                    "node": s["owner_id"],
                    "kind": "path",
                    "target": target,
                    "role": f"{s['hook']}:{pr.run}",
                    "by": P.MOMOTRON,
                },
            )
        return {"file": str(f), "sha256": digest, "target": target, **doc}

    def close(self, owner: str) -> dict:
        """Close an owner; pim's ``close_guarded`` refusal surfaces as ``close-guarded``."""
        oid = self._owner_ids()[owner]
        wh = self.pl._h(self.plan_ns)
        try:
            self.pl._call("node-close", wh.node_close, {"id": oid, "by": P.MOMOTRON})
        except MomoError as e:
            msg = (e.detail.get("pim") or {}).get("message", "")
            if "close_guarded" in msg:
                raise MomoError(
                    "close-guarded", f"{owner} cannot close: {msg}", owner=owner, pim=e.detail["pim"]
                ) from None
            raise
        return {"result": "ok", "owner": owner, "closed": True}

    def ready(self) -> list[str]:
        """Issue-app ready owners of the executing plan (aliases)."""
        h = self.pl._h(self.plan_ns)
        ready = self.pl._call("readiness", h.builtin, "readiness", {})["ready"]
        aliases = {v: k for k, v in self._owner_ids().items()}
        return sorted(aliases[r["id"]] for r in ready if r.get("ready") and r["id"] in aliases)
