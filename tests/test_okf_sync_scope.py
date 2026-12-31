# Copyright (c) 2026 James Dixson (dixson3). MIT License.
from contextlib import ExitStack
from types import SimpleNamespace

import pytest
from momotron_lib import okf_sync as S
from momotron_lib.errors import MomoError
from momotron_lib.graph_layout import PlanDir

pytestmark = pytest.mark.req("REQ-MOMO-020")


@pytest.fixture
def selected(tmp_path):
    ws = tmp_path / "workspace"
    (ws / "bundle").mkdir(parents=True)
    (ws / "evidence").mkdir()
    src = ws / "evidence/change.md"
    src.write_text("Selected evidence")
    doc = dict(
        version=1,
        change_id="change",
        accepted_statement="Record the change",
        targets=[dict(path="change.md", edit="revise")],
        sources=[
            dict(
                id="public",
                title="Change",
                resource="change",
                kind="public",
                files=[dict(path="evidence/change.md", sha256=S.digest(src.read_bytes()))],
            )
        ],
    )
    path = ws / "evidence/choice.json"
    path.write_bytes(S.canonical(doc))
    return ws, dict(
        bundle="bundle",
        selection="evidence/choice.json",
        selection_sha256=S.digest(path.read_bytes()),
        strict=False,
    )


def test_selection(selected):
    ws, args = selected
    with ExitStack() as stack:
        root = S.workspace_fd(stack, ws)
        assert "Selected evidence" not in str(S.selection(root, args))
        src = ws / "evidence/change.md"
        src.rename(ws / "old")
        src.symlink_to(ws / "old")
        with pytest.raises(OSError):
            S.selection(root, args)
        src.unlink()
        src.hardlink_to(ws / "old")
        with pytest.raises(ValueError):
            S.selection(root, args)
        src.unlink()
        with pytest.raises(FileNotFoundError):
            S.selection(root, args)
        src.write_text("Changed")
        with pytest.raises(ValueError):
            S.selection(root, args)


@pytest.mark.parametrize(
    "path",
    [
        "/tmp",
        "../x",
        "a//b",
        "a/./b",
        "a/../b",
        ".git/data",
        ".momotron/plans",
        "evidence",
        "runs/out",
        "plans/x",
        "research/export",
    ],
)
def test_raw(selected, path):
    with pytest.raises(ValueError):
        S.validate_params(dict(selected[1], bundle=path))


def test_pin(selected, tmp_path):
    ws, args = selected
    run = SimpleNamespace(
        plan=PlanDir(tmp_path / ".momotron/plans/test", project_root=tmp_path),
        path=tmp_path / "run",
        meta={"store": {"store_uuid": "uuid"}},
        run_id="run",
    )
    run.plan.path.mkdir(parents=True)
    run.path.mkdir()
    d = SimpleNamespace(
        run=run,
        workspace=ws,
        params=args,
        sync_context=dict(process_run="proc", owner="id", generation=1, mount="plan", mount_sha256="sha"),
    )
    pr = SimpleNamespace(run="proc", pid="okf-sync")
    with S.pinned(d, pr, True) as first:
        pass
    with S.pinned(d, pr, True) as retry:
        assert retry == first
    (ws / "bundle").rename(ws / "old")
    (ws / "bundle").mkdir()
    with pytest.raises(ValueError), S.pinned(d, pr, True):
        pass
    (ws / "bundle").rmdir()
    (ws / "old").rename(ws / "bundle")
    (first[0] / "binding.json").unlink()
    with pytest.raises(OSError), S.pinned(d, pr, True):
        pass


def test_live_scope(selected, tmp_path, pim_binding, monkeypatch):
    from momotron_lib import graph_layout as G
    from momotron_lib import graph_tools as T

    from tests.test_graph_tools import PLAN, _row
    from tests.test_okf_env import CACHE

    monkeypatch.setenv("UV_CACHE_DIR", str(CACHE))
    ws, args = selected
    (ws / "bundle/index.md").write_text("# Index\n")
    src = tmp_path / "sync.edn"
    src.write_text(PLAN.replace(':process "adr-tools"', ':process "okf-sync"'))
    project = tmp_path / "project"
    project.mkdir()
    plan = G.create_plan(project, "sync", template=src)
    run = plan.run(G.start(plan, pim_binding)["run_id"])
    with G.open_store(pim_binding, run.plan, run.store_dir) as store:
        d = T.Dispatcher(run, pim_binding, store, workspace=ws, params=args)
        pr = d.start_process("okf-sync")
        d.sync_context = dict(
            process_run=pr.run, owner="owner", generation=1, mount="plan", mount_sha256="digest"
        )
        expected = S.scope(d, pr, args)
        assert S.scope(d, pr, args, initial=False) == expected
        index = ws / "bundle/index.md"
        index.write_text("# Updated\n")
        with pytest.raises(ValueError):
            S.scope(d, pr, args)
        index.write_text("# Index\n")
        row = _row(d, pr, "scope")
        # A process started directly has no active owner invocation, even with copied scope params.
        with pytest.raises(MomoError):
            d.resolve(pr, row)
        with pytest.raises(MomoError):
            d.dispatch_tool(pr, row)
        assert set(expected) == {"scope_sha256", "destination_binding_sha256"}


def test_feedback_pair(tmp_path, pim_binding):
    from momotron_lib import pim_backend, render, serve

    from tests.test_graph_tools import PLAN

    root = tmp_path / "plans/demo"
    root.mkdir(parents=True)
    (root / "plan.edn").write_text(PLAN)
    revision = pim_backend.doc("validate", root / "plan.edn")["semantic_sha256"]
    (root / "plan.html").write_text(
        f'<meta name="momotron-revision" content="{revision}">' + render.review_scripts({"nodes": {}})
    )
    server = serve.ReviewServer(root)
    try:
        assert (
            server.save_comment(0, dict(id="first", target="plan", author="Alice", text="Original"))[0] == 200
        )
    finally:
        server.server_close()
    snap = root / serve.import_feedback(root)["snapshot"]
    files = {
        str(p.relative_to(tmp_path)): p.read_bytes()
        for p in [snap, snap.with_suffix(".md"), root / "plan.edn", root / "plan.html"]
    }
    S.feedback(files)
    for name in files:
        with pytest.raises(ValueError):
            S.feedback({k: v for k, v in files.items() if k != name})
    files[str(snap.with_suffix(".md").relative_to(tmp_path))] += b"unexpected"
    with pytest.raises(ValueError):
        S.feedback(files)


@pytest.mark.parametrize("mode", ["credential", "extra", "collision", "private", "duplicate"])
def test_rejected_evidence(selected, mode):
    ws, args = selected
    path = ws / args["selection"]
    doc = S.parse(path.read_bytes())
    source = doc["sources"][0]
    if mode == "credential":
        source_path = ws / source["files"][0]["path"]
        source_path.write_text("ghp_" + "A" * 32)
        source["files"][0]["sha256"] = S.digest(source_path.read_bytes())
    if mode == "extra":
        doc["unknown"] = True
    if mode == "collision":
        doc["targets"].append(dict(path="CHANGE.md", edit="add"))
    if mode == "private":
        source["files"][0]["path"] = "docs/private/item.md"
    data = S.canonical(doc)
    if mode == "duplicate":
        data = b'{"version":1,' + data[1:]
    path.write_bytes(data)
    args["selection_sha256"] = S.digest(data)
    with ExitStack() as stack, pytest.raises(ValueError):
        S.selection(S.workspace_fd(stack, ws), args)


@pytest.mark.parametrize("alias", ["link", "hardlink", "hidden"])
def test_destination_alias(selected, alias):
    ws, args = selected
    src = ws / "evidence/change.md"
    if alias == "link":
        (ws / "bundle/file.md").symlink_to(src)
    if alias == "hardlink":
        (ws / "bundle/file.md").hardlink_to(src)
    if alias == "hidden":
        (ws / "bundle/.git").mkdir()
    with pytest.raises((ValueError, OSError)), S.snapshot(ws, args["bundle"], sync=True):
        pass
