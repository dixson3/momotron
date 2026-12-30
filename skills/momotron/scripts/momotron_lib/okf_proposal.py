# Copyright (c) 2026 James Dixson (dixson3). MIT License.
"""Foreground-only compare. The packet on disk is a receipt, never authority."""

import os
import re
import stat
from contextlib import ExitStack
from pathlib import Path

from . import graph_planning as P
from . import graph_secrets, okf_pins
from . import graph_tools as T
from . import okf_sync as S
from .errors import MomoError

PID = "okf-sync"
COMPARE = "okf-sync#sync/compare"
ROLE = "agents/generator.md"
LIMIT = 1 << 20


def _invalid() -> MomoError:
    return MomoError("okf-proposal-invalid", "Invalid or stale foreground comparison")


def check(condition):
    if not condition:
        raise _invalid()


def protected(packet):
    return isinstance(packet, dict) and (
        packet.get("pid") == PID
        or str(packet.get("element", "")).startswith(PID + "#")
        or packet.get("kind") == "foreground"
    )


def reject_dispatch(packet):
    if protected(packet):
        raise MomoError("okf-foreground-only", "Use graph okf-context for foreground comparison")


def decision(attempt):
    return dict(
        action="okf-context",
        attempt=attempt,
        instructions=(
            f"Read graph okf-context PLAN --attempt {attempt} --workspace DIR. "
            "Give only the returned data to a foreground generator with no tools. "
            f"Submit its JSON with graph worker-reply PLAN --attempt {attempt} --result FILE."
        ),
    )


def current(controller, attempt=None, *, replay=False):
    """Identify the live occurrence via the active owner and its latest work invocation."""
    pl = controller.pl
    if PID not in pl.manifest["processes"]:
        return None
    state = controller.state()
    for alias, o in state.items():
        if o["props"].get("process") != PID:
            continue
        inv = controller._latest_work(alias, o)
        if inv is None:
            continue
        pr = T.ProcRun(PID, inv["run"], pl._ns(PID))
        d = pl._disp("worker")
        rows = d.show(pr)["occurrences"]
        for row in rows:
            if row["element"] != COMPARE or not row.get("attempts"):
                continue
            latest = row["attempts"][-1]
            if attempt is not None and latest["attempt"] != attempt:
                continue
            if row["status"] != "running" and not (replay and latest["status"] == "succeeded"):
                continue
            check(not o["closed"] and o["ready"] and row["kind"] == "task" and latest["actor"] == "worker")
            mount = controller.pol.exec_mount()
            check(inv["binding"]["plan"] == mount["name"])
            controller._require_ready(alias, state)
            try:
                _, scope = P._latest_accepted(rows, PID + "#sync/scope")
            except StopIteration:
                raise _invalid() from None
            return alias, o, pr, row, scope, mount
    return None


def notice(controller):
    active = current(controller)
    if active is None:
        return {}
    return {"result": "in-progress", "foreground": decision(active[3]["attempts"][-1]["attempt"])}


def receipt_for(pr, occurrence, attempt, alias, role):
    """The durable marker carries no worker prompt, result location or authority."""
    return dict(
        kind="foreground",
        pid=PID,
        namespace=pr.namespace,
        process_run=pr.run,
        occurrence=occurrence,
        attempt=attempt,
        element=COMPARE,
        owner=alias,
        actor="worker",
        role_sha256=role["sha256"],
    )


def pause(d, step, attempt, alias):
    check(
        step.element == COMPARE
        and step.kind == "agent"
        and d.claimant == "worker"
        and step.props["executor"]["role"] == ROLE
    )
    d.require_current(step.pr, step.occurrence, attempt)
    role = d._role(PID, ROLE)
    packet = receipt_for(step.pr, step.occurrence, attempt, alias, role)
    receipt = d.attempt_dir(attempt) / "packet.json"
    if receipt.exists() or receipt.is_symlink():
        check(
            receipt.is_file()
            and not receipt.is_symlink()
            and receipt.stat().st_size < 4096
            and S.parse(receipt.read_bytes()) == packet
        )
    else:
        T._write_json(receipt, packet)
    return decision(attempt)


def trusted(pl, attempt, workspace=None, *, replay=False):
    from . import graph_execute as X

    check(isinstance(attempt, str) and re.fullmatch("[0-9a-f]{64}", attempt))
    c = X.Controller(pl, pl.run.path, None)
    active = current(c, attempt, replay=replay)
    if active is None:
        raise _invalid()
    alias, o, pr, row, scope, mount = active
    ctx = dict(
        owner=o["id"],
        generation=o["generation"],
        mount=mount["name"],
        mount_sha256=mount["digest"],
        process_run=pr.run,
    )
    run = pl.run
    if workspace is None:
        with ExitStack() as stack:
            token = S.digest(S.canonical(dict(store=run.meta["store"]["store_uuid"], run=run.run_id, **ctx)))
            fd = S.directory(stack, None, [run.plan.cache_dir.parent, "cache", PID, token])
            guard = S.directory(stack, None, [run.path])
            guard_fd = os.open("sync-" + token, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=guard)
            stack.callback(os.close, guard_fd)
            info = os.fstat(guard_fd)
            check(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_size == 64)
            workspace = S.parse(S.read(fd, "binding.json", os.read(guard_fd, 65).decode(), 65536))[
                "destination"
            ]["workspace"]
    ws = S.workspace_path(workspace)
    params = o["props"]["params"]
    d = pl._disp(X.WORKER, ws, params)
    d.raw_workspace = workspace
    d.sync_context = ctx
    check(S.checked_scope(d, pr, params, initial=False) == scope)
    step = d.resolve(pr, d.row(pr, row["occurrence"]))
    check(step.element == COMPARE and step.kind == "agent" and step.props["executor"]["role"] == ROLE)
    role = d._role(PID, ROLE)
    packet = receipt_for(pr, row["occurrence"], attempt, alias, role)
    receipt = d.attempt_dir(attempt) / "packet.json"
    check(receipt.is_file() and not receipt.is_symlink() and receipt.stat().st_size < 4096)
    check(S.parse(receipt.read_bytes()) == packet)
    with S.pinned(d, pr) as (folder, stored, bound), ExitStack() as stack:
        check(bound == scope["destination_binding_sha256"])
        sha = scope["scope_sha256"]
        root = S.directory(stack, None, [folder])
        record = S.parse(S.read(root, sha + ".json", sha, 8 << 20))
        check(S.canonical(record["params"]) == S.canonical(params))
        check(record["invocation"] == stored["key"] and record["destination_binding_sha256"] == bound)
        view = material(d, record, role["text"], scope)
        check(S.selection(S.workspace_fd(stack, ws), params) == record["selection"])
        with S.snapshot(ws, params["bundle"], sync=True) as tree:
            check(tree.digest == record["membership"])
    return d, pr, {**packet, "role": role, "accepts": step.props["accepts"]}, view


def public_sources(root, doc):
    """Expose only explicitly selected public evidence and a digest for each input group."""
    sources = []
    source_bytes = 0
    for source in doc["sources"]:
        claims = []
        for item in source["files"]:
            if source["kind"] == "public":
                raw = S.read(root, item["path"], item["sha256"])
                source_bytes += len(raw)
                check(source_bytes <= LIMIT)
                claims.append(raw.decode())
        if source["kind"] == "feedback":
            # Only the accepted statement may cross the private review boundary.
            claims.append(doc["accepted_statement"])
        sources.append(dict(id=source["id"], sha256=S.digest(S.canonical(source)), claims=claims))
    return sources


def material(d, record, role, scope):
    params = record["params"]
    with ExitStack() as stack:
        root = S.workspace_fd(stack, d.workspace)
        doc = S.parse(S.read(root, params["selection"], params["selection_sha256"], 65536))
        check(S.selection(root, params) == record["selection"])
        sources = public_sources(root, doc)
        dest = S.directory(stack, root, S.path_parts(params["bundle"]))
        members = {m["name"]: m["sha256"] for m in record["members"] if m["kind"] == "file"}
        paths = {t["path"] for t in doc["targets"]}
        check(len(paths) <= 32)
        for name in list(paths):
            paths.update((parent / "index.md").as_posix() for parent in Path(name).parents)
        paths.add("log.md")
        check(len(paths) <= 128)
        folded = {m["name"].casefold(): m["name"] for m in record["members"]}
        for name in paths:
            for part in (Path(name), *Path(name).parents):
                key = part.as_posix()
                check(folded.get(key.casefold(), key) == key)
                if key != "." and part != Path(name):
                    check(key not in members)
        concepts = []
        total = 0
        for name in sorted(paths):
            sha = members.get(name)
            check(sha is not None or name.casefold() not in folded)
            text = S.read(dest, name, sha).decode() if sha else None
            total += len((text or "").encode())
            check(total <= LIMIT)
            concepts.append(dict(path=name, sha256=sha, body=text))
    guides = {}
    for capability in ("consume", "generate"):
        provider = okf_pins.provider(d.run.inputs_dir.parent, capability)
        guides[capability] = {
            k: v.decode()
            for k, v in provider.files.items()
            if k == "SKILL.md" or k.startswith("references/") and k.endswith(".md")
        }
        check("SKILL.md" in guides[capability])
    view = dict(
        **scope,
        role=role,
        guides=guides,
        change_id=doc["change_id"],
        accepted_statement=doc["accepted_statement"],
        targets=doc["targets"],
        sources=sources,
        comparison=concepts,
        contract=CONTRACT,
    )
    raw = S.canonical(view)
    check(len(raw) <= 2 << 20 and not graph_secrets.scan_value(view)[1])
    check(all(str(path).encode() not in raw for path in (d.workspace, d.run.path, d.run.plan.path)))
    return view


CONTRACT = "Return only status succeeded, summary, and outputs with both digests, route update or no-change, compared_paths [{path,sha256}] for the full comparison (null for absence), evidence [{id,sha256}] for all sources, rationale and proposed_changes [{path,base_sha256,intent,claim,citations:[source id]}]. Intent is create, definition, formatting or retire. No-change requires no edits."


def context(pl, attempt, workspace):
    try:
        check(workspace is not None)
        return trusted(pl, attempt, workspace)[-1]
    except (KeyError, ValueError, TypeError, OSError, IndexError, AttributeError, RecursionError):
        raise MomoError("okf-context-invalid", "Cannot verify foreground comparison") from None


def text(value, limit):
    check(
        type(value) is str
        and value.strip()
        and len(value.encode()) <= limit
        and all(c in "\n\t" or c.isprintable() for c in value)
    )


def read_reply(path):
    """Bound the foreground file and reject ambiguous keys before decoding a proposal."""
    try:
        with ExitStack() as stack:
            fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
            stack.callback(os.close, fd)
            info = os.fstat(fd)
            check(stat.S_ISREG(info.st_mode) and 0 < info.st_size <= 65536)
            raw = stack.enter_context(os.fdopen(fd, "rb", closefd=False)).read(65537)
            check(len(raw) == info.st_size)
            return S.parse(raw)
    except (ValueError, OSError, TypeError, RecursionError):
        raise MomoError("okf-proposal-invalid", "Invalid proposal file") from None


def validate(view, reply):
    check(
        type(reply) is dict
        and reply.keys() == {"status", "summary", "outputs"}
        and reply["status"] == "succeeded"
    )
    check(len(S.canonical(reply)) <= 65536 and not graph_secrets.scan_value(reply)[1])
    text(reply["summary"], 1024)
    out = reply["outputs"]
    if type(out) is not dict:
        raise _invalid()
    check(
        set(out)
        == {
            "scope_sha256",
            "destination_binding_sha256",
            "route",
            "compared_paths",
            "evidence",
            "rationale",
            "proposed_changes",
        }
    )
    for k in ("scope_sha256", "destination_binding_sha256"):
        check(out[k] == view[k])
    text(out["rationale"], 4096)
    compared = [dict(path=m["path"], sha256=m["sha256"]) for m in view["comparison"]]
    evidence = [dict(id=s["id"], sha256=s["sha256"]) for s in view["sources"]]
    check(
        S.canonical(out["compared_paths"]) == S.canonical(compared)
        and S.canonical(out["evidence"]) == S.canonical(evidence)
    )
    changes = out["proposed_changes"]
    targets = {t["path"] for t in view["targets"]}
    hashes = {r["path"]: r["sha256"] for r in compared}
    ids = {r["id"] for r in evidence}
    if type(changes) is not list:
        raise _invalid()
    check(len(changes) <= len(targets) and out["route"] == ("update" if changes else "no-change"))
    for change in changes:
        validate_change(change, targets, hashes, ids)


def validate_change(change, targets, hashes, ids):
    """Consume each selected concept at most once, including across duplicate paths."""
    check(type(change) is dict and set(change) == {"path", "base_sha256", "intent", "claim", "citations"})
    name = change["path"]
    check(
        isinstance(name, str)
        and name in targets
        and Path(name).name.casefold() not in ("log.md", "index.md")
        and name.endswith(".md")
        and all(part not in ("", ".", "..") for part in name.split("/"))
    )
    targets.remove(name)
    check(
        change["base_sha256"] == hashes[name]
        and change["intent"] in ("create", "definition", "formatting", "retire")
    )
    check((change["intent"] == "create") == (hashes[name] is None))
    text(change["claim"], 4096)
    refs = change["citations"]
    check(
        type(refs) is list
        and 0 < len(refs) <= len(ids)
        and all(isinstance(r, str) and r in ids for r in refs)
        and len(set(refs)) == len(refs)
    )


def is_attempt(pl, attempt):
    if PID not in getattr(pl, "manifest", {}).get("processes", {}):
        return False
    from . import graph_execute as X

    return current(X.Controller(pl, pl.run.path, None), attempt, replay=True) is not None


def accept(pl, attempt, reply, owner=None):
    from . import graph_execute as X

    try:
        d, pr, packet, view = trusted(pl, attempt, replay=True)
        check(owner is None or owner == packet["owner"])
        validate(view, reply)
        oc = T.scan_outcome(d.agent_outcome(packet, reply))
        check(oc.kind == "complete" and oc.outputs == reply["outputs"] and not oc.evidence.get("redactions"))
        adir = d.attempt_dir(attempt)
        pending = X.rewrites.live_json(pl.run.path, adir / "pending.json")
        row = d.require_current(pr, packet["occurrence"], attempt)
        if pending is None:
            check(row["status"] == "running")
            T.persist_agent(adir, oc)
        else:
            if pending["result_sha256"] != oc.digest:
                raise MomoError("pim-result-conflict", "Different proposal already submitted")
            check(
                {k: v for k, v in pending.items() if k not in ("persisted_at", "accepted_seq")}
                == _expected_pending(pl, pending, packet, attempt, oc, d.claimant)
            )
        return X.submit(
            pl, pr, packet["occurrence"], attempt, oc, d.claimant, packet["owner"], packet["element"]
        )
    except (ValueError, OSError, TypeError, KeyError, IndexError, RecursionError, AttributeError):
        raise MomoError("okf-proposal-invalid", "Invalid or stale proposal") from None


def _expected_pending(pl, pending, packet, attempt, outcome, claimant):
    from . import graph_execute as X

    expected = X._pending(packet, attempt, outcome, claimant)
    if pl.run.meta.get("control_version") or "control_generation" in pending:
        expected["control_generation"] = pl.control_generation
    return expected


def verify_pending(pl, pending):
    """Recover only a validated proposal, even after interruption before PIM submit."""
    from . import graph_execute as X

    attempt = pending["attempt"]
    d, _, packet, view = trusted(pl, attempt, replay=True)
    reply = X.rewrites.live_json(pl.run.path, d.attempt_dir(attempt) / "result.json")
    if reply is None:
        raise _invalid()
    validate(view, reply)
    oc = T.scan_outcome(d.agent_outcome(packet, reply))
    check(oc.kind == "complete" and not oc.evidence["redactions"] and oc.outputs == reply["outputs"])
    check(
        {k: v for k, v in pending.items() if k not in ("persisted_at", "accepted_seq")}
        == _expected_pending(pl, pending, packet, attempt, oc, d.claimant)
    )
