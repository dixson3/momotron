# Copyright (c) 2026 James Dixson (dixson3). MIT License.
"""Selection and destination binding for the opt-in OKF work process."""

import ctypes
import fcntl
import hashlib
import json
import os
import re
import stat
import tempfile
from contextlib import ExitStack, contextmanager
from datetime import UTC, datetime
from pathlib import Path

from . import graph_secrets, okf_dispatch, okf_env, okf_pins, pim_backend, render, serve
from .errors import MomoError
from .okf_boundary import snapshot

REVISION = "dfef2d1572aba0f9a1b7d305f6cf02836b62cce1"
MAX = 2 << 20
DIR = os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY


def require(condition):
    if not condition:
        raise ValueError("invalid OKF scope")


def required[T](value: T | None) -> T:
    if value is None:
        raise ValueError("invalid OKF scope")
    return value


def digest(data):
    return hashlib.sha256(data).hexdigest()


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def unique(items):
    result = dict(items)
    require(len(result) == len(items))
    return result


def parse(raw):
    value = json.loads(raw.decode("utf-8"), object_pairs_hook=unique)
    json.dumps(value, ensure_ascii=False, allow_nan=False).encode("utf-8")
    require(not graph_secrets.scan_value(value)[1])
    return value


def path_parts(name):
    require(isinstance(name, str) and 0 < len(name) <= 512)
    parts = name.split("/")
    require(
        len(parts) <= 32
        and all(re.fullmatch(r"[a-zA-Z0-9_-][a-zA-Z0-9_.-]*", x) and not x.endswith(".") for x in parts)
    )
    return parts


def validate_params(args):
    require(isinstance(args, dict))
    require(set(args) == {"bundle", "selection", "selection_sha256", "strict"})
    parts = path_parts(args["bundle"])
    require(
        not {p.lower() for p in parts}
        & {
            "plans",
            "runs",
            "archive",
            "archives",
            "evidence",
            "research",
            "exports",
            "reviews",
            "credentials",
            "sessions",
            "logs",
            "private",
        }
    )
    selection_parts = path_parts(args["selection"])
    require(selection_parts[0] == "evidence" and args["selection"].endswith(".json"))
    require(
        not {x.casefold() for x in selection_parts}
        & {
            "plans",
            "runs",
            "sessions",
            "private",
            "credentials",
            "reviews",
            "archive",
            "archives",
            "research",
            "exports",
            "logs",
            "comments",
        }
    )
    require(re.fullmatch("[a-f0-9]{64}", args["selection_sha256"]) and type(args["strict"]) is bool)


def directory(stack, root, parts):
    for part in parts:
        root = os.open(part, DIR, dir_fd=root)
        stack.callback(os.close, root)
    return root


def workspace_fd(stack, workspace):
    raw = os.fspath(workspace)
    require(isinstance(raw, str) and 0 < len(raw) <= 4096)
    if raw == "." and isinstance(workspace, Path):
        raw = os.getcwd()
    if not raw.startswith("/"):
        raw = os.getcwd() + "/" + raw
    require("\\" not in raw and all(x not in ("", ".", "..") for x in raw.split("/")[1:]))
    return directory(stack, None, ["/", *raw.split("/")[1:]])


def workspace_path(workspace):
    """Validate all original components before normalizing a sync workspace."""
    try:
        with ExitStack() as stack:
            workspace_fd(stack, workspace)
            return Path(workspace).absolute()
    except (OSError, TypeError, ValueError):
        raise MomoError("okf-sync-blocked", "Invalid OKF workspace") from None


def identity(fd):
    # Linux statx AT_EMPTY_PATH, STATX_BTIME. No ctime/mtime fallback on reuse.
    info = os.fstat(fd)
    birthtime = getattr(info, "st_birthtime_ns", None)
    if birthtime is not None:
        require(birthtime > 0)
        return [info.st_dev, info.st_ino, str(birthtime)]
    buf = ctypes.create_string_buffer(256)
    statx = ctypes.CDLL(None).statx
    require(statx(fd, b"", 0x1000, 0x800, buf) == 0 and int.from_bytes(buf.raw[:4], "little") & 0x800)
    birth = buf.raw[80:92].hex()
    require(int(birth, 16) > 0)
    return [info.st_dev, info.st_ino, birth]


def read(root, name, expected, limit=MAX):
    parts = path_parts(name)
    with ExitStack() as stack:
        parent = directory(stack, root, parts[:-1])
        fd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
        stack.callback(os.close, fd)
        info = os.fstat(fd)
        require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_size <= limit)
        data = stack.enter_context(os.fdopen(fd, "rb", closefd=False)).read(limit + 1)
        require(len(data) == info.st_size and digest(data) == expected)
        latest = os.stat(parts[-1], dir_fd=parent, follow_symlinks=False)
        require(os.path.samestat(info, latest) and latest.st_nlink == 1)
        require(not graph_secrets.scan_text(data.decode("utf-8"))[1])
        return data


def feedback(files):
    require(sum(k.endswith(".json") for k in files) == 1)
    name = next(k for k in files if k.endswith(".json"))
    require(re.fullmatch(r"plans/[\w-]+/reviews/feedback-\d{8}T\d{6}Z-[a-f0-9]{32}\.json", name))
    root = name.split("/reviews/")[0]
    md = name[:-5] + ".md"
    require(set(files) == {name, md, root + "/plan.html", root + "/plan.edn"})
    require(all(not graph_secrets.scan_text(raw.decode())[1] for raw in files.values()))
    html = files[root + "/plan.html"]
    text = html.decode()
    doc = render.extract_comments(text)
    with tempfile.TemporaryDirectory() as temp:
        src = Path(temp) / "plan.edn"
        src.write_bytes(files[root + "/plan.edn"])
        info = pim_backend.doc("validate", src)
    rev = info["semantic_sha256"]
    require(
        info["app"] == "issue"
        and info["role"] == "definition"
        and re.findall(r'<meta name="momotron-revision" content="([0-9a-f]{64})">', text) == [rev]
    )
    snap = parse(files[name])
    ids = [c["id"] for c in doc["comments"]]
    require(
        ids
        and all(isinstance(i, str) and i.strip() for i in ids)
        and len(set(ids)) == len(ids)
        and isinstance(snap["imported_at"], str)
    )
    require(datetime.fromisoformat(snap["imported_at"]).utcoffset() == UTC.utcoffset(None))
    expected = dict(
        type="Feedback",
        okf_spec="MOMOTRON-PLAN",
        html="plan.html",
        html_sha256=digest(html),
        comments_revision=doc["revision"],
        definition_digest=rev,
        comment_ids=ids,
        comments=doc["comments"],
        imported_at=snap["imported_at"],
    )
    require(
        canonical(snap) == canonical(expected)
        and files[md] == serve.feedback_markdown(Path(name), digest(html), doc)
    )


def selection(ws, args):
    validate_params(args)
    doc = parse(read(ws, args["selection"], args["selection_sha256"], 65536))
    require(isinstance(doc, dict))
    require(
        set(doc) == {"version", "change_id", "accepted_statement", "targets", "sources"}
        and type(doc["version"]) is int
        and doc["version"] == 1
    )
    require(re.fullmatch(r"[A-Za-z0-9_-]{1,80}", doc["change_id"]))
    require(isinstance(doc["accepted_statement"], str) and 0 < len(doc["accepted_statement"].strip()) <= 4096)
    seen = {args["selection"].casefold()}
    targets = []
    for key in ("targets", "sources"):
        require(isinstance(doc[key], list) and 1 <= len(doc[key]) <= 32)
    for target in doc["targets"]:
        require(
            set(target) == {"path", "edit"}
            and isinstance(target["edit"], str)
            and 0 < len(target["edit"].strip()) <= 2048
        )
        target_parts = path_parts(target["path"])
        require(
            not {part.casefold() for part in target_parts}
            & {
                "archive",
                "archives",
                "plans",
                "runs",
                "logs",
                "credentials",
                "reviews",
                "exports",
                "research",
                "private",
            }
        )
        require(target["path"].endswith((".md", ".json")) and target["path"].casefold() not in targets)
        targets.append(target["path"].casefold())
    refs = []
    total = 0
    for source in doc["sources"]:
        require(isinstance(source, dict))
        require(set(source) == {"id", "title", "resource", "kind", "files"})
        require(
            all(
                isinstance(source[k], str) and 0 < len(source[k].strip()) <= 256
                for k in ("title", "resource")
            )
        )
        require(re.fullmatch(r"[A-Za-z0-9_-]{1,80}", source["id"]) and source["id"].casefold() not in seen)
        seen.add(source["id"].casefold())
        require(
            source["kind"] in ("public", "feedback")
            and isinstance(source["files"], list)
            and 1 <= len(source["files"]) <= 4
        )
        files = {}
        for item in source["files"]:
            require(isinstance(item, dict))
            require(set(item) == {"path", "sha256"})
            name = item["path"]
            parts = path_parts(name)
            require(
                name.casefold() not in seen
                and not name.casefold().startswith(args["bundle"].casefold() + "/")
            )
            seen.add(name.casefold())
            if source["kind"] == "public":
                require(parts[0] in ("docs", "evidence") and name.endswith((".md", ".json")))
                require(
                    not {p.lower() for p in parts}
                    & {
                        "plans",
                        "runs",
                        "sessions",
                        "logs",
                        "comments",
                        "credentials",
                        "private",
                        "reviews",
                        "archive",
                        "research",
                        "exports",
                    }
                )
            else:
                require(
                    re.fullmatch(
                        r"plans/[\w-]+/(plan\.(html|edn)|reviews/feedback-\d{8}T\d{6}Z-[a-f0-9]{32}\.(json|md))",
                        name,
                    )
                )
            raw = read(ws, name, item["sha256"])
            total += len(raw)
            require(total <= 8 << 20)
            if name.endswith(".json"):
                parse(raw)
            files[name] = raw
        if source["kind"] == "feedback":
            feedback(files)
        refs.append(dict(id=source["id"], kind=source["kind"], files=source["files"]))
    return dict(change_id=doc["change_id"], targets=sorted(t["path"] for t in doc["targets"]), sources=refs)


def binding(workspace, bundle):
    with ExitStack() as stack:
        ws = workspace_fd(stack, workspace)
        dest = directory(stack, ws, path_parts(bundle))
        return dict(
            host=digest(Path("/etc/machine-id").read_bytes() + os.uname().nodename.encode()),
            workspace=str(Path(workspace).absolute()),
            bundle=bundle,
            workspace_identity=identity(ws),
            bundle_identity=identity(dest),
        )


def publish(path, data):
    require(len(data) <= 8 << 20)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as file:
        file.write(data)
        file.flush()
        os.fsync(file.fileno())
    try:
        os.link(file.name, path)
    finally:
        os.unlink(file.name)
    with ExitStack() as stack:
        os.fsync(required(directory(stack, None, [path.parent])))


def private(path):
    path.mkdir(mode=0o700, exist_ok=True)
    info = path.lstat()
    require(stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid() and not info.st_mode & 0o077)
    return path


@contextmanager
def pinned(dispatcher, pr, initial=False):
    run = dispatcher.run
    ctx = dispatcher.sync_context
    require(isinstance(ctx, dict) and ctx["process_run"] == pr.run and pr.pid == "okf-sync")
    key = dict(store=run.meta["store"]["store_uuid"], run=run.run_id, **ctx)
    token = digest(canonical(key))
    cache = run.plan.path.parents[1] / "cache"
    cache.mkdir(mode=0o700, exist_ok=True)
    require(not cache.is_symlink())
    require(cache.resolve() == cache.absolute())
    base = private(cache / "okf-sync")
    guard = run.path / ("sync-" + token)
    with os.fdopen(
        os.open(base / "lock", os.O_RDWR | os.O_NOFOLLOW | os.O_CREAT | os.O_NONBLOCK, 0o600), "r+b"
    ) as lock:
        info = os.fstat(lock.fileno())
        require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1)
        fcntl.flock(lock, fcntl.LOCK_EX)
        folder = base / token
        pin = folder / "binding.json"
        dest = binding(dispatcher.workspace, dispatcher.params["bundle"])
        if not folder.exists() and not folder.is_symlink():
            require(initial and not guard.exists() and not guard.is_symlink())
            private(folder)
            data = canonical(dict(key=key, destination=dest, now=datetime.now(UTC).isoformat()))
            publish(pin, data)
            publish(guard, digest(data).encode())
        private(folder)
        with ExitStack() as stack:
            fd = directory(stack, None, [folder])
            guard_dir = directory(stack, None, [run.path])
            guard_fd = os.open(guard.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=guard_dir)
            stack.callback(os.close, guard_fd)
            guard_stat = os.fstat(guard_fd)
            require(
                stat.S_ISREG(guard_stat.st_mode) and guard_stat.st_nlink == 1 and guard_stat.st_size == 64
            )
            raw = read(fd, pin.name, os.read(guard_fd, 65).decode(), 65536)
        stored = json.loads(raw)
        require(stored["key"] == key and stored["destination"] == dest)
        require(raw == canonical(stored))
        require(dispatcher.workspace.is_absolute() and dispatcher.workspace.samefile(dest["workspace"]))
        yield folder, stored, digest(raw)
        require(binding(dispatcher.workspace, dispatcher.params["bundle"]) == dest)


def scope(dispatcher, pr, params, *, initial=True):
    validate_params(params)
    require(isinstance(dispatcher.sync_context, dict))
    require(params["bundle"].casefold() != params["selection"].casefold())
    require(dispatcher.sync_context.keys() == {"owner", "generation", "mount", "mount_sha256", "process_run"})
    require(not graph_secrets.scan_value(params)[1])
    with ExitStack() as raw_stack:
        raw_fd = workspace_fd(raw_stack, dispatcher.raw_workspace)
        require(identity(raw_fd) == identity(workspace_fd(raw_stack, dispatcher.workspace)))
    require(canonical(dispatcher.params) == canonical(params))
    run = dispatcher.run
    tools = dispatcher.manifest["bundled_tools"]
    pins = okf_pins.verify(run.inputs_dir.parent, required=True)
    require(pins["revision"] == REVISION and okf_env.probe()["available"])
    for cap in ("consume", "generate"):
        okf_pins.provider(run.inputs_dir.parent, cap)
    with pinned(dispatcher, pr, initial=initial) as (folder, pin, bound), ExitStack() as stack:
        ws = workspace_fd(stack, dispatcher.workspace)
        refs = selection(ws, params)
        bundle_fd = directory(stack, ws, path_parts(params["bundle"]))
        try:
            os.stat(".okf-sync-intent", dir_fd=bundle_fd, follow_symlinks=False)
        except FileNotFoundError:
            pass
        else:
            raise MomoError("okf-intent-active", "Resolve the active sync attempt before discovery")
        call = dispatcher._tool_call("okf-scan", {"root": params["bundle"], "now": pin["now"]}, {}, "scope")
        with snapshot(dispatcher.workspace, params["bundle"], sync=True) as tree:
            names = set()
            for member in tree.members:
                path_parts(member.name)
                require(member.name.casefold() not in names)
                names.add(member.name.casefold())
                if member.kind == "file":
                    require(member.size <= MAX)
                    member_data = (tree.root / member.name).read_bytes()
                    require(not graph_secrets.scan_text(member_data.decode())[1])
                    if member.name.endswith(".json"):
                        parse(member_data)
            for target in refs["targets"]:
                require(
                    target.casefold() not in names
                    or target in {m.name for m in tree.members if m.kind == "file"}
                )
            report = okf_dispatch.run_pinned(run.inputs_dir, tools, dispatcher.workspace, call).evidence
            require(report["verdict"] == "pass" and tree.digest == report["membership"])
        require(refs == selection(ws, params))
        require(okf_pins.verify(run.inputs_dir.parent, required=True) == pins)
        record = dict(
            version=1,
            invocation=pin["key"],
            now=pin["now"],
            params=params,
            selection=refs,
            destination_binding_sha256=bound,
            process_sha256=dispatcher.manifest["processes"]["okf-sync"]["mount_sha256"],
            registry_sha256=tools["registry_sha256"],
            providers=pins,
            policy_sha256=digest(
                canonical(
                    dict(
                        strict=params["strict"],
                        revision=REVISION,
                        version=1,
                        implementation={
                            Path(module).name: digest(Path(module).read_bytes())
                            for module in (
                                __file__,
                                graph_secrets.__file__,
                                okf_dispatch.__file__,
                                serve.__file__,
                                render.__file__,
                                Path(__file__).with_name("okf_boundary.py"),
                            )
                        },
                    )
                )
            ),
            membership=report["membership"],
            members=report["members"],
            scan_sha256=digest(canonical(report)),
        )
        raw = canonical(record)
        require(len(raw) <= 8 << 20 and not graph_secrets.scan_value(record)[1])
        sha = digest(raw)
        path = folder / (sha + ".json")
        marker = folder / "scope.sha256"
        if not marker.exists():
            require(initial and not marker.is_symlink())
            if not path.exists():
                publish(path, raw)
            publish(marker, sha.encode())
        require(read(directory(stack, None, [folder]), marker.name, digest(sha.encode()), 64) == sha.encode())
        require(read(directory(stack, None, [folder]), path.name, sha, 8 << 20) == raw)
        return dict(scope_sha256=sha, destination_binding_sha256=bound)


def checked_scope(dispatcher, pr, args, *, initial=True):
    try:
        return scope(dispatcher, pr, args, initial=initial)
    except (OSError, ValueError, TypeError, KeyError, IndexError, AttributeError, RecursionError, MomoError):
        raise MomoError(
            "okf-sync-blocked", "Unable to verify OKF selection, destination or pinned inputs"
        ) from None
