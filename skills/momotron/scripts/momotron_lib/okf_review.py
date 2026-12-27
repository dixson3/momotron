# Copyright (c) 2026 James Dixson (dixson3). MIT License.
"""Sync work identity, pre-claim approvals and read-back of stage evidence."""

import time
from contextlib import ExitStack
from pathlib import Path

from . import (
    graph_planning as P,
)
from . import (
    graph_secrets,
)
from . import (
    graph_tools as T,
)
from . import (
    okf_proposal as Q,
)
from . import (
    okf_stage as A,
)
from . import (
    okf_sync as S,
)
from .errors import MomoError

PID = Q.PID
HOOKS = ("okf-tree", "okf-review", "okf-reconcile")
BASE = ("bundle", "selection", "selection_sha256", "strict")
FIELDS = ("scope_sha256", "destination_binding_sha256", "proposal_sha256", "staged_manifest_sha256")
TOOLS = {PID + "#sync/" + task: PID + "-" + task for task in ("scope", "stage", "finish")}
MAX_RECORD = 8 << 20


class Waiting(MomoError):
    """A request or a refusal stops one owner before claiming an attempt."""

    def __init__(self, request):
        super().__init__("okf-review-required", "Review the bound OKF operation", request=request)
        self.request = request


def _invalid() -> MomoError:
    return MomoError("okf-review-invalid", "OKF work, approval or pinned evidence is stale or invalid")


def check(ok):
    if not ok:
        raise _invalid()


def output(show, element):
    for item in reversed(show["occurrences"]):
        if item.get("element") == element:
            accepted = P._accepted_outputs(item)
            if accepted is not None:
                return accepted
    return None


def reserved(show):
    """Expose only the digests actually accepted by PIM in this invocation."""
    scope = output(show, PID + "#sync/scope") or {}
    prior = {k: scope[k] for k in FIELDS[:2] if k in scope}
    compare = output(show, Q.COMPARE)
    if compare is None:
        return prior
    check(prior and all(compare[k] == prior[k] for k in FIELDS[:2]))
    prior["proposal_sha256"] = S.digest(S.canonical(compare))
    staged = output(show, PID + "#sync/stage")
    if compare["route"] == "no-change":
        check(not compare["proposed_changes"] and staged is None)
        prior["staged_manifest_sha256"] = S.digest(S.canonical(dict(disposition="no-change", **prior)))
    elif staged:
        check(compare["route"] == "update")
        prior["staged_manifest_sha256"] = staged["staged_manifest_sha256"]
    return prior


def active(pl, alias, pr):
    """Use the current execution mount and latest owner invocation, never a cached packet."""
    from . import graph_execute as X

    c = X.Controller(pl, pl.run.path, None)
    owners = c.state()
    check(alias in owners and pr.pid == PID and pr.namespace == pl._ns(PID))
    owner = owners[alias]
    check(owner["props"].get("process") == PID and owner["kind"] == "task" and not owner["closed"])
    c._require_ready(alias, owners)
    mount = c.pol.exec_mount()
    inv = c._latest_work(alias, owner)
    check(inv and inv["run"] == pr.run and inv["binding"]["plan"] == mount["name"])
    ctx = dict(
        owner=owner["id"],
        generation=owner["generation"],
        mount=mount["name"],
        mount_sha256=mount["digest"],
        process_run=pr.run,
    )
    return ctx, owner["props"].get("params") or {}


def bind(dispatcher, pr, alias, params, shown):
    ctx, base = active(dispatcher.planner, alias, pr)
    check(S.canonical(base) == S.canonical(params) and set(params) == set(BASE))
    dispatcher.sync_context = ctx
    dispatcher.sync_owner = alias
    dispatcher.sync_inputs = reserved(shown)


def identity(d, pr):
    check(
        getattr(d, "planner", None) is not None
        and d.claimant == P.MOMOTRON
        and isinstance(d.sync_context, dict)
    )
    alias = getattr(d, "sync_owner", None)
    if alias is None:
        alias = next((a for a, n in _owners(d).items() if n["id"] == d.sync_context["owner"]), None)
    ctx, params = active(d.planner, alias, pr)
    check(ctx == d.sync_context and S.canonical(params) == S.canonical(d.params))
    check(d.store is d.planner.store and d.run is d.planner.run)
    check(
        d.planner._call("store-identity", d.store.store_identity)["store_id"]
        == d.run.meta["store"]["store_uuid"]
    )
    return alias, ctx


def _owners(d):
    from . import graph_execute as X

    return X.Controller(d.planner, d.workspace, None).state()


def expand(d, pr, element, raw):
    _, ctx = identity(d, pr)
    check(ctx["process_run"] == pr.run)
    digests = reserved(d.show(pr))
    if getattr(d, "sync_inputs", None) is not None:
        check(d.sync_inputs == digests)
    d.sync_inputs = digests
    check(set(raw) == set(BASE) and raw == {k: "{param:" + k + "}" for k in BASE})
    fields = FIELDS[: 0 if element.endswith("/scope") else 3 if element.endswith("/stage") else 4]
    return {**raw, **{name: "{param:" + name + "}" for name in fields}}


def owner_args(d, call):
    args = {key: call.args[key] for key in BASE}
    check(S.canonical(args) == S.canonical(d.params))
    return args


def artifact_dir(run):
    path = run.path / "artifacts"
    path.mkdir(mode=0o700, exist_ok=True)
    check(not path.is_symlink() and path.absolute() == path.resolve())
    return S.private(path / PID)


def publish(root, name, raw):
    check(len(raw) <= MAX_RECORD and not graph_secrets.scan_text(raw.decode())[1])
    file = root / name
    if not file.exists() and not file.is_symlink():
        try:
            S.publish(file, raw)
        except FileExistsError:
            pass
    with ExitStack() as stack:
        fd = S.directory(stack, None, [root])
        check(S.read(fd, name, S.digest(raw), MAX_RECORD) == raw)


def artifact(run, raw, suffix):
    sha = S.digest(raw)
    folder = artifact_dir(run)
    publish(folder, sha + suffix, raw)
    return (folder / (sha + suffix)).relative_to(run.path).as_posix()


def review_document(d, step, compare, manifest, proposal):
    doc = {
        k: manifest[k]
        for k in (
            "changes",
            "order",
            "diff",
            "strict",
            "validation",
            "warnings",
            "gaps",
            "needs_verification",
            "trust",
            "before",
            "after",
            "policy_sha256",
            "proposal_sha256",
            "scope_sha256",
            "destination_binding_sha256",
            "change_id",
            "now",
        )
    }
    doc["staged_manifest_sha256"] = S.digest(S.canonical(manifest))
    doc["evidence"] = compare["evidence"]
    doc["provenance"] = {
        k: manifest[k]
        for k in (
            "source_members",
            "process_sha256",
            "registry_sha256",
            "provider_sha256",
            "helper_sha256",
            "upstream_policy_sha256",
        )
    }
    for entry in doc["changes"]:
        check(not entry["path"].startswith("/") and entry["path"] in manifest["planned"])
    check(proposal == doc["proposal_sha256"])
    return doc


def display(phase, doc):
    if phase == HOOKS[2]:
        import json

        return (
            "# Reconcile interrupted OKF installation\n" + json.dumps(doc, indent=2, sort_keys=True)
        ).encode()
    if phase == HOOKS[0]:
        return ("# Planned OKF tree\n\n" + "".join(f"* {path}\n" for path in doc["tree"])).encode()
    import json

    rest = {k: v for k, v in doc.items() if k != "diff"}
    return (
        "# OKF private draft\n\n"
        + json.dumps(rest, indent=2, sort_keys=True, ensure_ascii=False)
        + "\n\n"
        + doc["diff"]
    ).encode()


def intervention(d, step, phase, subject, doc, *, issue):
    """A public render and a private commitment to its exact request and first human answer."""
    pl = d.planner
    evidence = S.canonical(doc)
    rendered = display(phase, doc)
    location = artifact(d.run, rendered, ".txt")
    proof = artifact(d.run, evidence, ".json")
    condition = dict(
        **subject, phase=phase, report_sha256=S.digest(evidence), review_sha256=S.digest(rendered)
    )
    binding = S.digest(S.canonical(condition))
    key = phase + ":" + binding
    rid = P._sha(key)[:16]
    choices = ["continue", "stop"] if phase == HOOKS[0] else ["approve", "reject", "stop"]
    if phase == HOOKS[2]:
        choices = ["reconcile", "stop"]
    props = dict(
        hook=phase,
        generation=subject["generation"],
        subject=binding,
        options=choices,
        owner=subject["owner"],
        run=step.pr.run,
        review_path=location,
        report_path=proof,
        okf_binding=condition,
    )
    with S.pinned(d, step.pr) as (folder, _, _):
        receipt = folder / ("review-" + rid + ".json")
        history = [i for i in pl.interventions() if i["request_id"] == rid]
        if not history:
            check(issue and not receipt.exists() and not receipt.is_symlink())
            title = "Review the planned OKF tree" if phase == HOOKS[0] else "Review exact OKF changes"
            if phase == HOOKS[2]:
                title = "Review interrupted OKF installation and restoration"
            iv = pl.raise_request(key, reason=f"{title}. Read {location} in this run.", title=title, **props)
            S.publish(receipt, S.canonical(dict(subject=condition, node=iv["id"])))
        else:
            check(len(history) == 1)
            iv = history[0]
        check(all(S.canonical(iv.get(k)) == S.canonical(v) for k, v in props.items()))
        with ExitStack() as stack:
            S.read(
                S.directory(stack, None, [folder]),
                receipt.name,
                S.digest(S.canonical(dict(subject=condition, node=iv["id"]))),
                4096,
            )
        if iv["status"] == "open" or iv.get("action") != choices[0]:
            raise Waiting(iv)
        approved(iv, d.run)
        return dict(request_id=rid, subject=binding, approval_sha256=answer_hash(iv))


def answer_hash(iv):
    return S.digest(
        S.canonical(
            {
                k: iv[k]
                for k in (
                    "id",
                    "request_id",
                    "generation",
                    "hook",
                    "owner",
                    "run",
                    "subject",
                    "action",
                    "answered_by",
                    "note",
                    "okf_binding",
                )
            }
        )
    )


def approved(iv, run):
    check(iv["status"] == "answered" and iv.get("answered_by") and iv["action"] == iv["options"][0])
    expected = answer_hash(iv)
    root = artifact_dir(run)
    with ExitStack() as stack:
        fd = S.directory(stack, None, [root])
        S.read(fd, "answer-" + iv["request_id"] + ".sha256", S.digest(expected.encode()), 64)


def seal_answer(pl, iv, sets):
    """Called only inside Planner.answer's lock, after its first-human and role checks."""
    if iv["hook"] not in HOOKS:
        return
    check(iv["subject"] == S.digest(S.canonical(iv["okf_binding"])))
    check(
        sets["answered_by"].strip()
        and sets["answered_by"].strip().casefold()
        not in {"worker", "controller", "agent", "momotron", "observer", "system", "tool"}
    )
    check(iv["request_id"] == P._sha(iv["hook"] + ":" + iv["subject"])[:16])
    check(live(pl, iv))
    revalidate_request(pl, iv)
    publish(
        artifact_dir(pl.run), "answer-" + iv["request_id"] + ".sha256", answer_hash({**iv, **sets}).encode()
    )


def live(pl, iv):
    from . import graph_execute as X

    view = iv.get("okf_binding")
    if not isinstance(view, dict):
        return False
    c = X.Controller(pl, pl.run.path, None)
    for alias, owner in c.state().items():
        if owner["id"] != iv["owner"] or owner["closed"] or owner["props"].get("process") != PID:
            continue
        inv = c._latest_work(alias, owner)
        mount = c.pol.exec_mount()
        if not inv or inv["run"] != iv["run"] or inv["binding"]["plan"] != mount["name"]:
            return False
        if owner["generation"] != iv["generation"] or mount["digest"] != view["mount_sha256"]:
            return False
        proc = T.ProcRun(PID, inv["run"], pl._ns(PID))
        rows = pl._disp(P.MOMOTRON).show(proc)["occurrences"]
        return any(r["occurrence"] == view["occurrence"] and r["status"] == "running" for r in rows) or any(
            r["occurrence"] == view["occurrence"] for r in pl._disp(P.MOMOTRON).actionable(proc)
        )
    return False


def invocation(d, step):
    name, ctx = identity(d, step.pr)
    params = owner_args(d, step.call)
    rows = d.show(step.pr)
    prior = reserved(rows)
    check(
        {k: v for k, v in step.call.args.items() if k not in BASE}
        == {k: prior[k] for k in FIELDS if k in step.call.args}
    )
    record = output(rows, PID + "#sync/scope")
    check(S.checked_scope(d, step.pr, params, initial=False) == record)
    compare, doc = P._latest_accepted(rows["occurrences"], Q.COMPARE)
    attempt = compare["attempts"][-1]["attempt"]
    verified, pr, _, view = Q.trusted(d.planner, attempt, d.raw_workspace, replay=True)
    check(pr == step.pr and verified.sync_context == ctx)
    Q.validate(view, dict(status="succeeded", summary="Verify accepted proposal", outputs=doc))
    with S.pinned(d, pr) as (folder, pin, bound):
        check(bound == doc["destination_binding_sha256"])
        subject = {**pin["key"], **ctx, **prior, "occurrence": step.occurrence, "compare_attempt": attempt}
        subject["mount_namespace"] = step.pr.namespace
        subject["owner_alias"] = name
    return doc, subject, folder


def verify(d, step, *, issue=False):
    """Called before claim, execution, replay and commit of every successful PIM result."""
    alias, ctx = identity(d, step.pr)
    call = step.call
    check(call and TOOLS.get(step.element) == call.tool and not step.checks)
    node = d._call(
        "node-show", d._h(step.pr.namespace).node_show, {"id": d.row(step.pr, step.occurrence)["element_id"]}
    )["node"]
    executor = node["props"]["executor"]
    check(executor["tool"] == call.tool and executor["kind"] == "tool" and not node["props"].get("checks"))
    raw = expand(d, step.pr, step.element, executor["args"])
    expected = d._tool_call(call.tool, raw, executor.get("limits"), step.element, PID)
    check(call == expected)
    base = owner_args(d, call)
    if call.tool in ("okf-sync-scope", "okf-sync-finish"):
        from . import okf_finish as F

        with ExitStack() as stack:
            dest = S.directory(stack, S.workspace_fd(stack, d.workspace), S.path_parts(d.params["bundle"]))
            if F.present(dest, F.INTENT):
                check(
                    call.tool == "okf-sync-finish"
                    and d.occurrence(step.pr, step.occurrence)["status"] == "running"
                )
    if call.tool == "okf-sync-scope":
        check(not set(d.params).intersection(FIELDS) and call.spec["mode"] == "read-only")
        return {}
    if call.tool == "okf-sync-finish":
        from . import okf_finish as F

        resume = F.recovery(d, step, issue=issue)
        if resume is not None:
            return resume
    proposal, subject, folder = invocation(d, step)
    paths = A.D.plan_paths(proposal["proposed_changes"]) if proposal["route"] == "update" else []
    if not paths:
        check(call.tool == "okf-sync-finish" and len(proposal["evidence"]) and proposal["compared_paths"])
        return {"route": "no-change", "evidence_sha256": subject["staged_manifest_sha256"]}
    policy_hash = A.policy(d.planner, paths)
    subject.update(
        policy_sha256=policy_hash, operation_key=d.operation_key(step, call), script_sha256=call.script_sha256
    )
    with S.pinned(d, step.pr) as (root, _, bound), ExitStack() as stack:
        check(root == folder and bound == subject["destination_binding_sha256"])
        fd = S.directory(stack, None, [root])
        scope = subject["scope_sha256"]
        record = S.parse(S.read(fd, scope + ".json", scope, 8 << 20))
    names = {m["name"]: m["kind"] for m in record["members"]}
    planned = set(paths)
    for name in paths:
        check(names.get(name, "file") == "file")
        for part in Path(name).parents:
            if part != Path("."):
                check(names.get(part.as_posix(), "directory") == "directory")
                names[part.as_posix()] = "directory"
    check(len(names | dict.fromkeys(paths)) == len({p.casefold() for p in set(names) | planned}))
    if call.tool == "okf-sync-stage":
        check(proposal["route"] == "update" and set(paths) <= {r["path"] for r in proposal["compared_paths"]})
        if len(paths) <= 10:
            return {"count": len(paths)}
        doc = dict(
            tree=sorted(
                name + ("/" if names.get(name) == "directory" else "") for name in set(names) | planned
            ),
            planned=paths,
            count=len(paths),
            policy_sha256=policy_hash,
        )
        return intervention(d, step, HOOKS[0], subject, doc, issue=issue)
    check(call.tool == "okf-sync-finish")
    sha = subject["staged_manifest_sha256"]
    private, manifest = A.accepted_stage(d, step.pr, sha)
    check(manifest["policy_sha256"] == policy_hash and manifest["planned"] == paths)
    check(manifest["compare_attempt"] == subject["compare_attempt"])
    raw = S.canonical(manifest)
    manifest_path = artifact(d.run, raw, ".manifest.json")
    check(S.digest(raw) == sha)
    proof = review_document(d, step, proposal, manifest, subject["proposal_sha256"])
    proof["selection_sha256"] = base["selection_sha256"]
    proof["invocation"] = dict(subject)
    proof["manifest_path"] = manifest_path
    return intervention(d, step, HOOKS[1], subject, proof, issue=issue)


def guard(d, step, *, issue=False):
    try:
        return verify(d, step, issue=issue)
    except (
        ValueError,
        KeyError,
        TypeError,
        IndexError,
        StopIteration,
        AttributeError,
        RecursionError,
        OSError,
    ):
        raise MomoError(
            "okf-review-blocked",
            "Recheck the active invocation, pinned proposal, policy, inputs and destination",
        ) from None


def run_pinned(d, step, call):
    start = time.monotonic()
    check(step.call is call)
    key = d.operation_key(step, call)
    props = dict(tool=call.tool, mode=call.spec["mode"], limits=call.limits, operation_key=key)
    outcome = guard(d, step)
    meta = d.occurrence(step.pr, step.occurrence)
    check(meta["status"] == "running" and meta["attempts"][-1]["actor"] == d.claimant)
    base = owner_args(d, call)
    if call.spec["mode"] == "write":
        check(call.spec["postcondition"] == ["--check"])
    if call.tool == "okf-sync-scope":
        outputs = S.checked_scope(d, step.pr, base)
    elif call.tool == "okf-sync-stage":
        check(call.spec["mode"] == "write" and call.spec["postcondition"] == ["--check"])
        outputs = A.checked_stage(d, step, call)
        sha = outputs["staged_manifest_sha256"]
        with S.pinned(d, step.pr) as (folder, _, _), ExitStack() as stack:
            fd = S.directory(stack, None, [folder, sha])
            raw = S.read(fd, "manifest.json", sha, 8 << 20)
            artifact(d.run, raw, ".manifest.json")
        props["postcondition"] = True
    else:
        from . import okf_finish as F

        outputs, props["artifacts"] = F.run(d, step, outcome)
        props["postcondition"] = True
    check(time.monotonic() - start <= call.limits["timeout"])
    check(
        not T.check_shape(outputs, call.spec["outputs"], step.element)
        and len(S.canonical(outputs)) <= call.limits["max_output_bytes"]
    )
    check(
        all(
            isinstance(v, str) and len(v) == 64 and all(c in "0123456789abcdef" for c in v)
            for k, v in outputs.items()
            if k != "disposition"
        )
    )
    check(guard(d, step) == outcome)
    check(time.monotonic() - start <= call.limits["timeout"])
    return outputs, None, {**props, "outputs": outputs, "sync": outcome}


def revalidate_request(pl, iv):
    """Verify a waiting subject again before blessing an answer, including CLI restarts."""
    from . import graph_execute as X

    binding = iv["okf_binding"]
    c = X.Controller(pl, pl.run.path, None)
    alias = binding["owner_alias"]
    owner = c.state()[alias]
    invocation = c._latest_work(alias, owner)
    if not invocation or invocation["run"] != iv["run"]:
        raise _invalid()
    proc = T.ProcRun(PID, invocation["run"], pl._ns(PID))
    if iv["hook"] == HOOKS[2]:
        from . import okf_finish as F

        ctx, params = active(pl, alias, proc)
        token = S.digest(
            S.canonical(dict(store=pl.run.meta["store"]["store_uuid"], run=pl.run.run_id, **ctx))
        )
        location = pl.run.plan.path.parents[1] / "cache" / PID / token
        raw = F.load(location, "binding.json", binding["destination_binding_sha256"])["destination"][
            "workspace"
        ]
        worker = pl._disp(P.MOMOTRON, Path(raw), params)
        worker.raw_workspace = raw
        bind(worker, proc, alias, params, worker.show(proc))
        try:
            worker.resolve(proc, worker.row(proc, binding["occurrence"]))
        except Waiting as wait:
            check(wait.request == iv)
            return
        check(False)
    d, actual, _, view = Q.trusted(pl, binding["compare_attempt"], replay=True)
    check(actual == proc and view["scope_sha256"] == binding["scope_sha256"])
    worker = pl._disp(P.MOMOTRON, d.workspace, d.params)
    worker.raw_workspace = d.raw_workspace
    bind(worker, proc, alias, d.params, d.show(proc))
    row = worker.row(proc, binding["occurrence"])
    try:
        worker.resolve(proc, row)
    except Waiting as pause:
        check(pause.request == iv)
        return
    raise MomoError("okf-stale-review", "The request no longer guards this invocation")


def _verify_pending(pl, pending, workspace=None):
    """Authorize a saved successful payload against PIM again before settling a crash."""
    from . import graph_execute as X

    if pending["element"] == PID + "#sync/finish":
        # Accepted payloads may outlive the active mount, workspace or even its owner.
        check(pending["pid"] == PID and pending["namespace"] == pl._ns(PID))
        check(
            pending["claimant"] == P.MOMOTRON and pending["kind"] == "complete" and not pending.get("reason")
        )
        proc = T.ProcRun(PID, pending["process_run"], pl._ns(PID))
        row = pl._disp(P.MOMOTRON).require_current(proc, pending["occurrence"], pending["attempt"])
        check(row["element"] == pending["element"])
        if row["status"] == "succeeded":
            prev = row["attempts"][-1]
            check(prev["actor"] == pending["claimant"] and prev["status"] == "succeeded")
            check(prev["outputs"] == pending["outputs"] and prev["result"] == pending["result"])
            check(T.Outcome("complete", prev["outputs"], prev["result"]).digest == pending["result_sha256"])
            return
    c = X.Controller(pl, pl.run.path, None)
    alias = (
        pending["owner"]
        if "owner" in pending
        else next(
            (
                name
                for name, iv in c.state().items()
                if iv["props"].get("process") == PID
                and (c._latest_work(name, iv) or {}).get("run") == pending["process_run"]
            ),
            None,
        )
    )
    check(alias and pending["claimant"] == P.MOMOTRON)
    proc = T.ProcRun(PID, pending["process_run"], pl._ns(PID))
    ctx, params = active(pl, alias, proc)
    check(pending["namespace"] == proc.namespace and pending["pid"] == PID and pending["element"] in TOOLS)
    check(X._require_attempt(pending["attempt"]) == pending["attempt"])
    adir = pl.run.path / "attempts" / pending["attempt"]
    logged = X.rewrites.live_json(pl.run.path, adir / "attempt.json")
    if not logged:
        raise _invalid()
    check(logged["attempt"] == pending["attempt"] and logged["occurrence"] == pending["occurrence"])
    check(logged["result_sha256"] == pending["result_sha256"])
    check(
        logged["element"] == pending["element"]
        and logged["kind"] == pending["kind"]
        and logged["result"] == pending["result"]
    )
    row = pl._disp(P.MOMOTRON).require_current(proc, pending["occurrence"], pending["attempt"])
    check(row["element"] == pending["element"] and row["attempts"][-1]["actor"] == pending["claimant"])
    check(row["status"] in ("running", "succeeded"))
    oc = T.Outcome("complete", pending["outputs"], pending["result"])
    check(oc.digest == pending["result_sha256"] and not pending.get("reason"))
    check(pending["outputs"] == logged["tool"]["outputs"])
    if pending["element"] == PID + "#sync/finish":
        check(
            logged["outputs"] == oc.outputs and logged["tool"]["operation_key"] == oc.result["operation_key"]
        )
        check(row["status"] == "running")
        from . import okf_finish as F

        token = S.digest(
            S.canonical(dict(store=pl.run.meta["store"]["store_uuid"], run=pl.run.run_id, **ctx))
        )
        location = pl.run.plan.path.parents[1] / "cache" / PID / token
        destination = F.load(
            location, "binding.json", pending["result"]["args"]["destination_binding_sha256"]
        )["destination"]["workspace"]
        if workspace is None:
            raise _invalid()
        path = Path(workspace)
        check(str(path.absolute()) == destination)
        d = pl._disp(P.MOMOTRON, path, params)
        d.raw_workspace = workspace
        bind(d, proc, alias, params, d.show(proc))
        step = d.resolve(proc, d.row(proc, pending["occurrence"]))
        check(
            step.element == pending["element"]
            and d.operation_key(step, step.call) == logged["tool"]["operation_key"]
        )
        oc.evidence = logged
        verify_submit(d, step, pending["attempt"], oc)
        return d, step, oc
    if pending["element"] == PID + "#sync/scope":
        # The attempt packet has no authority to select the destination on replay.
        from contextlib import ExitStack

        token = S.digest(
            S.canonical(dict(store=pl.run.meta["store"]["store_uuid"], run=pl.run.run_id, **ctx))
        )
        with ExitStack() as stack:
            root = S.directory(stack, None, [pl.run.plan.path.parents[1], "cache", PID, token])
            key = pending["outputs"]["destination_binding_sha256"]
            workspace = S.parse(S.read(root, "binding.json", key, 65536))["destination"]["workspace"]
    else:
        show = pl._disp(P.MOMOTRON).show(proc)
        compare = next(
            row
            for row in reversed(show["occurrences"])
            if row["element"] == Q.COMPARE and P._accepted_outputs(row)
        )
        workspace = Q.trusted(pl, compare["attempts"][-1]["attempt"], replay=True)[0].workspace
    d = pl._disp(P.MOMOTRON, workspace, params)
    if row["status"] == "succeeded":
        check(P._accepted_outputs(row) == pending["outputs"])
        # An accepted PIM occurrence may have lost its ack. Never stage or finish it again.
        if pending["element"] == PID + "#sync/stage":
            d.sync_context = ctx
            accepted = pending["outputs"]["staged_manifest_sha256"]
            A.accepted_stage(d, proc, accepted)
        elif pending["element"] == PID + "#sync/scope":
            d.sync_context = ctx
            check(S.checked_scope(d, proc, params, initial=False) == pending["outputs"])
        else:
            check(False)
        return
    bind(d, proc, alias, params, d.show(proc))
    step = d.resolve(proc, d.row(proc, pending["occurrence"]))
    check(d.operation_key(step, step.call) == logged["tool"]["operation_key"])
    check(guard(d, step) == logged["tool"]["sync"])
    if step.call.tool == "okf-sync-stage":
        check(A.stage(d, step, step.call) == pending["outputs"])
    elif step.call.tool == "okf-sync-scope":
        check(S.checked_scope(d, proc, params, initial=False) == pending["outputs"])
    else:
        check(False)


def protected_pending(pl, pending):
    if PID in getattr(pl, "manifest", {}).get("processes", {}) and pending.get("attempt"):
        from . import graph_execute as X

        attempt = X._require_attempt(pending["attempt"])
        saved = X.rewrites.live_json(pl.run.path, pl.run.path / "attempts" / attempt / "attempt.json")
        if saved and saved.get("element") == PID + "#sync/finish" and saved.get("kind") == "complete":
            check(pending.get("element") == saved["element"] and pending.get("kind") == "complete")
            return True
    if (
        PID not in getattr(pl, "manifest", {}).get("processes", {})
        or pending.get("kind") != "complete"
        or pending.get("element") == Q.COMPARE
    ):
        return False
    return (
        pending.get("namespace") == pl._ns(PID)
        or pending.get("pid") == PID
        or pending.get("element") in TOOLS
    )


def verify_submit(d, step, attempt, oc):
    """The direct Dispatcher.submit route needs the same checks as controller recovery."""
    current = d.require_current(step.pr, step.occurrence, attempt)
    check(current["element"] == step.element and current["attempts"][-1]["actor"] == d.claimant)
    check(oc.kind == "complete" and not T.check_shape(oc.outputs, step.call.spec["outputs"], step.element))
    check(guard(d, step) == oc.evidence["tool"]["sync"])
    if step.call.tool == "okf-sync-finish":
        check(current["status"] == "running")

        from . import okf_finish as F

        check(
            oc.result
            == dict(
                tool=step.call.tool,
                version=step.call.spec["version"],
                mode=step.call.spec["mode"],
                script_sha256=step.call.script_sha256,
                args=step.call.args,
                checks=[],
                artifacts=oc.result["artifacts"],
                operation_key=d.operation_key(step, step.call),
            )
        )
        check(F.run(d, step, guard(d, step), verify_only=True) == (oc.outputs, oc.result["artifacts"]))
    elif step.call.tool == "okf-sync-stage":
        check(oc.outputs == A.stage(d, step, step.call))
    elif step.call.tool == "okf-sync-scope":
        check(oc.outputs == S.checked_scope(d, step.pr, d.params, initial=False))
    else:
        check(False)


def verify_pending(pl, pending, workspace=None):
    try:
        return _verify_pending(pl, pending, workspace)
    except (ValueError, KeyError, TypeError, IndexError, AttributeError, StopIteration, OSError):
        raise MomoError("okf-pending-invalid", "Cannot authenticate the pending sync attempt") from None
