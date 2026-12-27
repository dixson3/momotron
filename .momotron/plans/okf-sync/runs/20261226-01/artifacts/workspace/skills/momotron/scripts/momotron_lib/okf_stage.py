# Copyright (c) 2026 James Dixson (dixson3). MIT License.
"""Reproducible OKF drafts. Only the private stage is writable in this phase."""

import difflib
import os
import re
import stat
import subprocess
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory, TemporaryFile
from urllib.parse import unquote, urlsplit

from . import graph_planning as P
from . import graph_secrets, okf_boundary, okf_dispatch, okf_env, okf_pins, okf_protocol
from . import okf_draft as D
from . import okf_proposal as Q
from . import okf_sync as S
from .errors import MomoError
from .okf_sync import canonical, digest, require

MAX_DIFF = 2 << 20


def policy(planned, paths):
    """Never execute a formatter. Use the execution path's precise selector."""
    from . import graph_execute as X
    from . import graph_policy as Y

    doc, source = Y.Policy(planned).load()
    for rule in doc.get("format") or []:
        if X.formatter_matches(rule, paths):
            raise MomoError("okf-formatter-forbidden", "A project formatter selects a protected OKF output")
    return digest(canonical(dict(document=doc, sha256=source["sha256"])))


def parser(d, call):
    """Attest both copies and execute the approved, locked helper outside the tree."""
    tools = d.manifest["bundled_tools"]
    pins = okf_pins.verify(d.run.inputs_dir.parent, required=True)
    entry = tools["tools"]["okf-sync-stage"]
    script = call.script
    require(call.tool == "okf-sync-stage" and script == d.run.inputs_dir / "tools" / entry["script"])
    require(call.script_sha256 == entry["script_sha256"])
    with ExitStack() as stack:
        root = S.directory(stack, None, [d.run.inputs_dir, "tools", "scripts"])
        program = S.read(root, script.name, entry["script_sha256"])
        lock = S.read(root, script.name + ".lock", pins["files"]["adapter/okf_adapter.py.lock"])
        adapter = (d.run.inputs_dir / "okf/adapter/okf_adapter.py").read_bytes()
        require(digest(adapter) == pins["files"]["adapter/okf_adapter.py"])
        header = adapter.split(b"# ///\n", 1)[0] + b"# ///\n"
        require(header.startswith(b"# /// script\n") and program.startswith(header))

    def parse(documents):
        if not documents:
            return []
        data = canonical(documents)
        require(len(data) <= 2 << 20)

        def execute(argv, cwd, env, timeout):
            # Bound helper output as well as input. Never expose the source documents in argv.
            with TemporaryFile() as stream:
                stream.write(data)
                stream.seek(0)
                return okf_protocol.capture(argv, cwd, env, timeout, 8 << 20, 65536, stdin=stream)

        with TemporaryDirectory() as temp:
            helper = Path(temp) / script.name
            helper.write_bytes(program)
            helper.with_name(script.name + ".lock").write_bytes(lock)
            process = okf_env.invoke("parse", script=helper, capture=execute, timeout=call.limits["timeout"])
        require(process.returncode == 0 and len(process.stdout) <= 8 << 20)
        result = S.parse(process.stdout)
        require(isinstance(result, list) and len(result) == len(documents))
        return result

    return parse


def metadata(files, parse):
    paths = sorted(files)
    docs = [D.split(files[p])[0] for p in paths]
    return dict(zip(paths, parse(docs), strict=True))


def changeset(files, selection, proposal, now, parse):
    """Produce only an overlay; never expose the approved source tree to the writer."""
    changes = proposal["proposed_changes"]
    permitted = D.plan_paths(changes)
    edits = {t["path"]: t["edit"] for t in selection["targets"]}
    refs = {s["id"]: D.citation(s) for s in selection["sources"]}
    concepts = {c["path"]: c for c in changes}
    require(len(concepts) == len(changes) and set(concepts) <= edits.keys())
    baseline = metadata({p: files[p] for p in concepts if p in files}, parse)
    draft = {}
    expected = {}
    reverification = []
    for name, item in sorted(concepts.items()):
        sources = [refs[key] for key in item["citations"]]
        draft[name], expected[name], semantic = D.render(
            name, files.get(name), baseline.get(name), edits[name], item, sources, now, selection["change_id"]
        )
        require(not graph_secrets.scan_text(draft[name].decode())[1])
        if semantic:
            reverification.append(name)
    for name in permitted:
        if Path(name).name == "index.md":
            entries = {p: m for p, m in expected.items() if Path(name).parent in Path(p).parents}
            draft[name] = D.index_document(name, files.get(name), entries)
    events = [f"{name} {digest(data)}" for name, data in sorted(draft.items()) if files.get(name) != data]
    draft["log.md"] = D.history(files.get("log.md", b"# Log\n"), now[:10], selection["change_id"], events)
    require(sorted(draft) == permitted)
    require(sum(map(len, draft.values())) <= 8 << 20)
    verify_content(draft, expected, parse, concepts, refs)
    return draft, reverification, expected


def verify_content(draft, expected, parse, concepts, refs):
    selected = {name: draft[name] for name in concepts}
    verified = metadata(selected, parse)
    root = metadata({"index.md": draft["index.md"]}, parse)["index.md"]["values"]
    require(root["okf_version"] == "0.3")
    for name, info in verified.items():
        meta = info["values"]
        require(canonical(meta) == canonical(expected[name]))
        body = D.split(selected[name])[1]
        notes = D.definitions(body)
        cited = concepts[name]["citations"]
        statement = concepts[name]["claim"].strip() + "".join("[^" + s + "]" for s in cited)
        require(statement in body)
        for key in cited:
            ref = refs[key]
            require(notes.get(key) in (ref["title"], ref["title"] + " (" + ref["resource"] + ")"))
        for key in D.LABEL.findall(body):
            require(key in notes and any(source["id"] == key for source in meta["sources"]))
        for key in cited:
            require(body.count("[^" + key + "]:") == 1)
        for path, text in draft.items():
            if Path(path).name == "index.md" and Path(path).parent in Path(name).parents:
                require(D.index_document(path, text, {name: meta}) == text)


def verify_tree(tree, expected, original_dirs=()):
    members = {m.name: m.sha256 for m in tree.members if m.kind == "file"}
    require(members == {k: digest(v) for k, v in expected.items()})
    directories = {p.as_posix() for name in expected for p in Path(name).parents if p != Path(".")}
    require({m.name for m in tree.members if m.kind == "directory"} == directories | set(original_dirs))
    require(len({m.name.casefold() for m in tree.members}) == len(tree.members))
    for member in tree.members:
        S.path_parts(member.name)
        if member.kind == "file":
            require(not graph_secrets.scan_text(expected[member.name].decode())[1])


def target(tree, name, href, *, resource=False):
    require(type(href) is str and href and all(ch.isprintable() and not ch.isspace() for ch in href))
    url = urlsplit(href)
    require(
        not href.startswith("//") and "\\" not in unquote(href) and not re.search(r"%(?![\da-fA-F]{2})", href)
    )
    if url.scheme:
        require(
            url.scheme.lower() in ("https", "http", "urn", "doi", "mailto")
            and not url.username
            and not url.password
            and (url.scheme not in ("http", "https") or bool(url.hostname))
        )
        return
    require(not url.netloc and (resource or not unquote(href).startswith("/")))
    require(not re.search(r"%[0-9a-fA-F]{2}", unquote(url.path)))
    status, member = tree.target(name, href, resource=resource)
    require(status == "found" and member in {m.name for m in tree.members if m.kind == "file"})


def verify_links(tree, files, meta):
    for name, data in files.items():
        if not name.endswith(".md"):
            continue
        text = data.decode()
        if name in meta:
            fields = meta[name]["values"]
            text = D.split(data)[1]
            for source in fields.get("sources", []):
                target(tree, name, source["resource"], resource=True)
            for key in ("resource", "superseded_by"):
                if fields.get(key):
                    target(tree, name, fields[key], resource=True)
            if fields.get("superseded_by"):
                other = fields["superseded_by"].lstrip("/")
                require(
                    other in meta
                    and other != name
                    and meta[other]["values"].get("status") not in ("draft", "deprecated")
                    and meta[other]["values"].get("type")
                )
        require(not re.search(r"(?m)^\[(?!\^)[^\]\n]+\]:", text))
        for link in D.LINK.finditer(text):
            target(tree, name, link[2])
        require("](" not in D.LINK.sub("", text))
        require(not re.search(r"(?i)<(?:img|iframe|script|a)\b|\]\[[^\]^]+\]", text))


def report(d, ws, root, now, tid, expected):
    args = dict(root=root, now=now)
    if tid == "okf-validate":
        args["strict"] = d.params["strict"]
    call = d._tool_call(tid, args, {}, "stage")
    result = okf_dispatch.run_pinned(d.run.inputs_dir, d.manifest["bundled_tools"], ws, call)
    report = result.evidence
    require(report["membership"] == expected)
    if report["verdict"] != "pass":
        raise MomoError(
            "okf-stage-validation",
            "The pinned OKF check rejected the private tree",
            check=tid,
            code_id=report["code"],
            findings=report.get("findings", [])[:128],
        )
    return result


def diff(name, old, new):
    lines = difflib.unified_diff(
        (old or b"").decode().splitlines(True),
        new.decode().splitlines(True),
        fromfile=("a/" + name if old is not None else "/dev/null"),
        tofile="b/" + name,
        lineterm="\n",
        n=3,
    )
    return "".join(
        line if line.endswith("\n") else line + "\n\\ No newline at end of file\n" for line in lines
    )


def build(d, record, choice, proposal, parse, root, policy_hash):
    params = record["params"]
    bundle = params["bundle"]
    now = record["now"]
    with okf_boundary.snapshot(d.workspace, bundle, sync=True) as tree:
        require(tree.digest == record["membership"])
        base = {m.name: (tree.root / m.name).read_bytes() for m in tree.members if m.kind == "file"}
        empty_dirs = [m.name for m in tree.members if m.kind == "directory"]
    overlay, recheck, expected_metadata = changeset(base, choice, proposal, now, parse)
    result = {**base, **overlay}
    changed = sorted(p for p in overlay if base.get(p) != result[p])
    require(changed and policy(d.planner, changed) == policy_hash)
    after = root / "tree"
    after.mkdir(mode=0o700)
    for name in empty_dirs:
        (after / name).mkdir(parents=True, exist_ok=True)
    for name, data in sorted(result.items()):
        dst = after / name
        dst.parent.mkdir(parents=True, exist_ok=True)
        with dst.open("xb") as f:
            f.write(data)
    with okf_boundary.snapshot(root, "tree", sync=True) as final:
        verify_tree(final, result, empty_dirs)
        docs = metadata(
            {p: raw for p, raw in result.items() if p.endswith(".md") and raw.startswith(b"---")}, parse
        )
        verify_links(final, result, docs)
        verify_content(
            {p: result[p] for p in overlay},
            expected_metadata,
            parse,
            {e["path"]: e for e in proposal["proposed_changes"]},
            {s["id"]: D.citation(s) for s in choice["sources"]},
        )
        checked = report(d, root, "tree", now, "okf-validate", final.digest)
        scanned = report(d, root, "tree", now, "okf-scan", final.digest)
        by_path = {c["path"]: c for c in scanned.candidates}
        for name, values in expected_metadata.items():
            scanned_item = by_path[name]
            require(scanned_item["id"] == name.removesuffix(".md") and scanned_item["type"] == values["type"])
            if name in recheck and values.get("verified"):
                require(scanned_item["verified_before_change"] and scanned_item["trust"] == "unverified")
        with okf_boundary.snapshot(root, "tree", sync=True) as fresh:
            require(fresh.digest == final.digest)
        verify_tree(final, result, empty_dirs)
        changes = [
            dict(path=p, before_sha256=digest(base[p]) if p in base else None, after_sha256=digest(result[p]))
            for p in changed
        ]
        patch = "".join(diff(p, base.get(p), result[p]) for p in changed)
        require(0 < len(patch.encode()) <= MAX_DIFF and not graph_secrets.scan_text(patch)[1])
        findings = checked.evidence["findings"]
        return dict(
            version=1,
            now=now,
            strict=params["strict"],
            change_id=choice["change_id"],
            scope_sha256=proposal["scope_sha256"],
            destination_binding_sha256=proposal["destination_binding_sha256"],
            proposal_sha256=digest(canonical(proposal)),
            params_sha256=digest(canonical(params)),
            source_members=record["selection"]["sources"],
            invocation=record["invocation"],
            process_sha256=record["process_sha256"],
            registry_sha256=record["registry_sha256"],
            upstream_policy_sha256=record["policy_sha256"],
            provider_sha256=digest(canonical(record["providers"])),
            policy_sha256=policy_hash,
            planned=sorted(overlay),
            changes=changes,
            order=sorted(changed, key=lambda p: (p == "log.md", p)),
            before=record["membership"],
            after=final.digest,
            diff=patch,
            validation=dict(
                verdict=checked.evidence["verdict"],
                code=checked.evidence["code"],
                findings=findings,
                sha256=digest(canonical(checked.evidence)),
            ),
            warnings=[f for f in findings if f["level"] == "warning"],
            codes=sorted({item["code"] for item in findings}),
            gaps=[],
            needs_verification=sorted(recheck),
            scan_sha256=digest(canonical(scanned.evidence)),
            trust=[
                {
                    k: r.get(k)
                    for k in ("path", "status", "current", "trust", "generated_at", "verified_before_change")
                }
                for r in scanned.candidates
                if r["path"] in overlay
            ],
        )


def attest(d, step, call):
    """Recover the accepted PIM proposal for this process, not a caller-supplied edit list."""
    require(step.pr.pid == "okf-sync" and step.element == "okf-sync#sync/stage")
    from . import okf_review as R

    R.owner_args(d, call)
    R.guard(d, step)
    require(call.tool == "okf-sync-stage" and getattr(d, "planner", None) is not None)
    row = d.occurrence(step.pr, step.occurrence)
    require(
        row["element"] == step.element
        and row["status"] == "running"
        and row["attempts"][-1]["actor"] == d.claimant
    )
    rows = d.show(step.pr)["occurrences"]
    compare = next(r for r in reversed(rows) if r["element"] == Q.COMPARE and P._accepted_outputs(r))
    attempt = compare["attempts"][-1]["attempt"]
    authenticated, pr, packet, view = Q.trusted(d.planner, attempt, d.raw_workspace, replay=True)
    require(pr == step.pr and authenticated.sync_context == d.sync_context)
    proposal = P._accepted_outputs(compare)
    require(proposal["route"] == "update")
    Q.validate(view, dict(status="succeeded", summary="Stage selected concepts", outputs=proposal))
    return proposal, attempt


def _inputs(d, pr, proposal):
    with S.pinned(d, pr) as (folder, pin, binding), ExitStack() as stack:
        require(binding == proposal["destination_binding_sha256"])
        root = S.directory(stack, None, [folder])
        sha = proposal["scope_sha256"]
        record = S.parse(S.read(root, sha + ".json", sha, 8 << 20))
        require(record["invocation"] == pin["key"] and record["now"] == pin["now"])
        require(canonical(d.params) == canonical(record["params"]))
        ws = S.workspace_fd(stack, d.workspace)
        doc = S.parse(S.read(ws, d.params["selection"], d.params["selection_sha256"], 65536))
        require(S.selection(ws, d.params) == record["selection"])
        return folder, record, doc


def recheck(d, pr, manifest, stage_root):
    """Run on private bytes again before presenting, accepting, or applying a draft."""
    require(
        S.checked_scope(d, pr, d.params, initial=False)
        == {key: manifest[key] for key in ("scope_sha256", "destination_binding_sha256")}
    )
    require(
        not stage_root.is_symlink() and {p.name for p in stage_root.iterdir()} == {"tree", "manifest.json"}
    )
    with ExitStack() as stack:
        fd = S.directory(stack, None, [stage_root])
        S.read(fd, "manifest.json", digest(canonical(manifest)), 8 << 20)
    with okf_boundary.snapshot(stage_root, "tree", sync=True) as tree:
        require(tree.digest == manifest["after"])
        current = {m.name: m.sha256 for m in tree.members if m.kind == "file"}
        require(all(current[e["path"]] == e["after_sha256"] for e in manifest["changes"]))
    require(policy(d.planner, manifest["planned"]) == manifest["policy_sha256"])
    concrete = [entry["path"] for entry in manifest["changes"]]
    require(concrete == sorted(set(concrete)) and set(concrete) <= set(manifest["planned"]))
    require(policy(d.planner, concrete) == manifest["policy_sha256"])


def sync_private(root):
    """Make every private file durable before publishing its parent pointer."""
    for _folder, _dirs, files, fd in os.fwalk(root, topdown=False, follow_symlinks=False):
        for name in files:
            fd_file = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
            try:
                st = os.fstat(fd_file)
                require(stat.S_ISREG(st.st_mode) and st.st_nlink == 1)
                os.fchmod(fd_file, 0o600)
                os.fsync(fd_file)
            finally:
                os.close(fd_file)
        os.fchmod(fd, 0o700)
        os.fsync(fd)


def restore_missing(d, pr, folder, root, sha, manifest, proposal):
    """Rebuild only absent bytes. A mismatching survivor is evidence of drift, never a repair target."""
    bound, record, choice = _inputs(d, pr, proposal)
    require(folder == bound and not root.is_symlink())
    require(manifest["policy_sha256"] == policy(d.planner, manifest["planned"]))
    require(manifest["planned"] == D.plan_paths(proposal["proposed_changes"]))
    raw = canonical(manifest)
    require(digest(raw) == sha)
    with TemporaryDirectory(dir=folder, prefix="rebuild-") as temp:
        other = Path(temp)
        entry = d.manifest["bundled_tools"]["tools"]["okf-sync-stage"]
        require(entry["script_sha256"] == manifest["helper_sha256"])
        from types import SimpleNamespace

        helper = SimpleNamespace(
            tool="okf-sync-stage",
            script=d.run.inputs_dir / "tools" / entry["script"],
            script_sha256=entry["script_sha256"],
            limits={"timeout": 60},
        )
        regenerated = build(d, record, choice, proposal, parser(d, helper), other, manifest["policy_sha256"])
        for key in ("compare_attempt", "stage_occurrence", "helper_sha256"):
            regenerated[key] = manifest[key]
        require(canonical(regenerated) == raw)
        S.publish(other / "manifest.json", raw)
        sync_private(other)
        recheck(d, pr, manifest, other)
        with S.pinned(d, pr) as (bound, _, _):
            require(bound == folder)
            if not root.exists() and not root.is_symlink():
                other.rename(root)
            else:
                expected = {p.relative_to(other) for p in other.rglob("*")}
                observed = {p.relative_to(root) for p in root.rglob("*")}
                require(observed < expected)
                with ExitStack() as stack:
                    for rel in sorted(observed):
                        if (other / rel).is_dir():
                            S.directory(stack, None, [root, *rel.parts])
                        else:
                            payload = (other / rel).read_bytes()
                            S.read(
                                S.directory(stack, None, [root, *rel.parts[:-1]]),
                                rel.name,
                                digest(payload),
                                max(1, len(payload)),
                            )
                for rel in sorted(expected - observed):
                    with ExitStack() as stack:
                        dest = S.directory(stack, None, [root, *rel.parts[:-1]])
                        if (other / rel).is_dir():
                            os.mkdir(rel.name, 0o700, dir_fd=dest)
                        else:
                            os.link(other / rel, rel.name, dst_dir_fd=dest, follow_symlinks=False)
                            (other / rel).unlink()
                        os.fsync(dest)
            sync_private(root)
            with okf_boundary.snapshot(root, "tree", sync=True) as tree:
                require(tree.digest == manifest["after"])


def stage_bytes(d, pr, folder, sha, proposal):
    root = folder / sha
    require(not root.is_symlink())
    with ExitStack() as stack:
        try:
            raw = S.read(S.directory(stack, None, [root]), "manifest.json", sha, 8 << 20)
        except FileNotFoundError:
            raw = S.read(
                S.directory(stack, None, [d.run.path, "artifacts", Q.PID]),
                sha + ".manifest.json",
                sha,
                8 << 20,
            )
    manifest = S.parse(raw)
    require(raw == canonical(manifest) and digest(canonical(proposal)) == manifest["proposal_sha256"])
    if root.exists():
        require(root.is_dir() and not root.is_symlink())
    for change in manifest["changes"]:
        S.path_parts(change["path"])
    if (
        not (root / "manifest.json").exists()
        or not (root / "tree").exists()
        or any(not (root / "tree" / m["path"]).exists() for m in manifest["changes"])
    ):
        restore_missing(d, pr, folder, root, sha, manifest, proposal)
    return root, raw, manifest


def accepted_stage(d, pr, sha):
    """Load the exact PIM-accepted stage for review or preflight. Never derive a new one here."""
    require(pr.pid == Q.PID and isinstance(sha, str) and re.fullmatch(r"[0-9a-f]{64}", sha))
    rows = d.show(pr)["occurrences"]
    occurrence = next(
        r for r in reversed(rows) if r["element"] == Q.PID + "#sync/stage" and P._accepted_outputs(r)
    )
    require(P._accepted_outputs(occurrence) == {"staged_manifest_sha256": sha})
    compare = next(r for r in reversed(rows) if r["element"] == Q.COMPARE and P._accepted_outputs(r))
    proposal = P._accepted_outputs(compare)
    with S.pinned(d, pr) as (folder, pin, binding):
        root = folder / sha
        require(not root.is_symlink())
    root, raw, manifest = stage_bytes(d, pr, folder, sha, proposal)
    with S.pinned(d, pr) as (bound, pin, binding):
        require(bound == folder)
        require(raw == canonical(manifest) and binding == manifest["destination_binding_sha256"])
        require(manifest["invocation"] == pin["key"] and manifest["now"] == pin["now"])
        require(
            manifest["stage_occurrence"] == occurrence["occurrence"]
            and manifest["compare_attempt"] == compare["attempts"][-1]["attempt"]
        )
        require(manifest["proposal_sha256"] == digest(canonical(proposal)))
        require(manifest["planned"] == D.plan_paths(proposal["proposed_changes"]))
    recheck(d, pr, manifest, root)
    return root, manifest


def stage(d, step, call):
    proposal, attempt = attest(d, step, call)
    folder, record, choice = _inputs(d, step.pr, proposal)
    paths = D.plan_paths(proposal["proposed_changes"])
    require(set(paths) <= {r["path"] for r in proposal["compared_paths"]})
    pin = policy(d.planner, paths)
    key = digest(canonical(dict(scope=proposal["scope_sha256"], compare=attempt, proposal=proposal)))
    bind = folder / ("policy-" + key + ".sha256")
    with S.pinned(d, step.pr) as (bound, _, _), ExitStack() as stack:
        require(bound == folder)
        if not bind.exists() and not bind.is_symlink():
            S.publish(bind, pin.encode())
        S.read(S.directory(stack, None, [bound]), bind.name, digest(pin.encode()), 64)
    marker = folder / ("stage-" + key + ".sha256")
    if marker.exists() or marker.is_symlink():
        with ExitStack() as stack:
            fd = S.directory(stack, None, [folder])
            marker_fd = os.open(marker.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
            stack.callback(os.close, marker_fd)
            info = os.fstat(marker_fd)
            require(stat.S_ISREG(info.st_mode) and info.st_size == 64 and info.st_nlink == 1)
            sha = os.read(marker_fd, 65).decode()
            require(re.fullmatch("[0-9a-f]{64}", sha))
            root, raw, manifest = stage_bytes(d, step.pr, folder, sha, proposal)
            require(raw == canonical(manifest))
            require(
                manifest["compare_attempt"] == attempt
                and manifest["proposal_sha256"] == digest(canonical(proposal))
                and manifest["stage_occurrence"] == step.occurrence
                and manifest["helper_sha256"] == call.script_sha256
            )
            require(manifest["planned"] == paths and manifest["policy_sha256"] == pin)
            recheck(d, step.pr, manifest, root)
            return dict(staged_manifest_sha256=sha)
    with TemporaryDirectory(dir=folder, prefix="draft-") as temp:
        root = Path(temp)
        manifest = build(d, record, choice, proposal, parser(d, call), root, pin)
        manifest.update(
            compare_attempt=attempt, stage_occurrence=step.occurrence, helper_sha256=call.script_sha256
        )
        raw = canonical(manifest)
        require(len(raw) <= 8 << 20 and not graph_secrets.scan_value(manifest)[1])
        sha = digest(raw)
        S.publish(root / "manifest.json", raw)
        sync_private(root)
        recheck(d, step.pr, manifest, root)
        with S.pinned(d, step.pr) as (bound, _, _):
            require(bound == folder)
            final = folder / sha
            if not final.exists():
                root.rename(final)
            require(not final.is_symlink() and {n.name for n in final.iterdir()} == {"tree", "manifest.json"})
            with ExitStack() as stack:
                S.read(S.directory(stack, None, [final]), "manifest.json", sha, 8 << 20)
            with okf_boundary.snapshot(final, "tree", sync=True) as tree:
                require(tree.digest == manifest["after"])
            if not marker.exists():
                S.publish(marker, sha.encode())
            with ExitStack() as stack:
                S.read(S.directory(stack, None, [folder]), marker.name, digest(sha.encode()), 64)
    return dict(staged_manifest_sha256=sha)


def before_finish(dispatcher, pr):
    """Enforce stage integrity and formatter refusal even on a recovered finish."""
    try:
        rows = dispatcher.show(pr)["occurrences"]
        compare = next(r for r in reversed(rows) if r["element"] == Q.COMPARE and P._accepted_outputs(r))
        if P._accepted_outputs(compare)["route"] == "no-change":
            return
        row = next(
            r for r in reversed(rows) if r["element"] == Q.PID + "#sync/stage" and P._accepted_outputs(r)
        )
        accepted_stage(dispatcher, pr, P._accepted_outputs(row)["staged_manifest_sha256"])
    except (KeyError, ValueError, TypeError, StopIteration, OSError, AttributeError, IndexError):
        raise MomoError("okf-stage-blocked", "Unable to attest the accepted draft") from None


def checked_stage(dispatcher, step, call):
    try:
        return stage(dispatcher, step, call)
    except (
        ValueError,
        KeyError,
        TypeError,
        StopIteration,
        OSError,
        RecursionError,
        IndexError,
        AttributeError,
        subprocess.SubprocessError,
        OverflowError,
    ):
        raise MomoError("okf-stage-blocked", "Unable to build or verify a private OKF draft") from None
