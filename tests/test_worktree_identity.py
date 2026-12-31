import shutil
import subprocess
from pathlib import Path

import pytest
from momotron_lib import graph_execute as X
from momotron_lib.worktree import probe
from test_graph_execute import _wait_dead, _x

pytestmark = pytest.mark.req("REQ-MOMO-025")


def git(root, *args):
    subprocess.run(["git", "-C", root, *args], check=True, capture_output=True)


@pytest.fixture
def linked(tmp_path, workspace):
    repo = tmp_path / "primary"
    repo.mkdir()
    git(repo, "init")
    git(
        repo,
        "-c",
        "user.name=Test",
        "-c",
        "user.email=test@example.org",
        "commit",
        "--allow-empty",
        "-m",
        "base",
    )
    root = tmp_path / "delivery one"
    git(repo, "worktree", "add", "-b", "delivery", root)
    shutil.copytree(workspace, root, dirs_exist_ok=True)
    (root / "nested").mkdir()
    return root


@pytest.mark.parametrize("mode", ["agent", "native"])
def test_manual_lease_prevents_first_binding(setup, linked, fake_acpx, tmp_path, mode):
    pl = setup()
    controller = X.Controller(pl, linked, None, owner="manual")
    controller.acquire()
    try:
        before = X._controller_doc(pl.run)
        code, result = _x(
            tmp_path,
            pl,
            fake_acpx,
            "execute",
            "--controller",
            mode,
            "--workspace",
            linked,
            "--require-linked-worktree",
        )
        assert code == 2 and result["error"]["code"] == "controller-busy", result
        assert X._controller_doc(pl.run) == before
        assert not fake_acpx["log"].exists()
    finally:
        controller.release("idle")


def test_relative_registration(linked):
    # The Git setting is ignored by older Git, which still exercises the default.
    repo = linked.parent / "primary"
    relative = linked.parent / "another link"
    git(repo, "-c", "worktree.useRelativePaths=true", "worktree", "add", "-b", "relative", relative)
    registration = probe(relative)
    assert registration["root"] == str(relative)
    assert registration["ref"] == "refs/heads/relative"
    backlink = Path(registration["git_dir"]) / "gitdir"
    backlink.write_text(str(linked / ".git"))
    with pytest.raises(X.MomoError) as invalid:
        probe(relative)
    assert invalid.value.code == "worktree-unavailable"


def test_probe(linked, monkeypatch):
    monkeypatch.setenv("GIT_DIR", str(linked.parent / "primary" / ".git"))
    assert probe(linked / "nested")["root"] == str(linked)


@pytest.mark.parametrize("mode", ["native", "agent"])
@pytest.mark.parametrize("backend", ["edn", "ladybug"])
def test_guard(setup, linked, fake_acpx, tmp_path, mode, backend):
    pl = setup(backend=backend)

    def execute(path, *flags):
        return _x(
            tmp_path, pl, fake_acpx, "execute", "--controller", mode, "--wait", "--workspace", path, *flags
        )

    flag = "--require-linked-worktree"
    for path in [tmp_path / "primary", tmp_path, tmp_path / "missing"]:
        code, error = execute(path, flag)
        assert code == 2, error
        assert not fake_acpx["log"].exists()
        assert "worktree" not in X._controller_doc(pl.run)
    code, result = execute(linked / "nested", flag)
    assert code in (0, 12), result
    binding = X._controller_doc(pl.run)["worktree"]
    assert result["receipt"]["worktree"] == binding["receipt"]
    assert binding["root"] == str(linked)
    git(linked, "switch", "-c", "other")
    before = fake_acpx["log"].read_bytes()
    for flags in [(), (flag,)]:
        code, error = execute(linked, *flags)
        assert code == 2 and "branch-mismatch" in str(error), error
        assert X._controller_doc(pl.run)["worktree"] == binding
        assert fake_acpx["log"].read_bytes() == before
    git(linked, "switch", "--detach")
    code, error = _x(tmp_path, pl, fake_acpx, "resume", "--workspace", linked)
    assert code == 2 and "detached" in str(error), error
    git(linked, "switch", "delivery")
    code, result = _x(tmp_path, pl, fake_acpx, "resume")
    assert code == 0 and result["worktree"] == binding["receipt"], result


def test_run_and_move(setup, linked, tmp_path, fake_acpx):
    pl = setup()
    code, result = _x(
        tmp_path,
        pl,
        fake_acpx,
        "run",
        "--workspace",
        linked / "nested",
        "--require-linked-worktree",
        "--controller",
        "native",
        historical=False,
    )
    assert code == 0, result
    before = fake_acpx["log"].read_bytes()
    moved = tmp_path / "moved"
    git(tmp_path / "primary", "worktree", "move", linked, moved)
    code, error = _x(tmp_path, pl, fake_acpx, "resume", "--workspace", moved)
    assert code == 2 and "worktree-moved" in str(error), error
    git(tmp_path / "primary", "worktree", "remove", "--force", moved)
    code, error = _x(tmp_path, pl, fake_acpx, "resume")
    assert code == 2 and "worktree-unavailable" in str(error), error
    git(tmp_path / "primary", "worktree", "add", linked, "delivery")
    code, error = _x(tmp_path, pl, fake_acpx, "resume")
    assert code == 2 and "worktree-mismatch" in str(error), error
    assert before == fake_acpx["log"].read_bytes()


def test_historical_delivery_after_commit(setup, linked, tmp_path, fake_acpx):
    from momotron_lib import graph_layout as G
    from momotron_lib.worktree import verify

    pl = setup(backend="edn")
    with X._controller_lock(pl.run):
        pinned = verify(pl.run, linked, require=True)["worktree"]
    latest = G.rerun(pl.run.plan, pl.pim, backend="edn")
    git(
        linked,
        "-c",
        "user.name=Test",
        "-c",
        "user.email=test@example.org",
        "commit",
        "--allow-empty",
        "-m",
        "advance",
    )
    code, result = _x(tmp_path, pl, fake_acpx, "resume")
    assert code == 0 and result["worktree"] == pinned, result
    git(linked, "switch", "-c", "changed")
    for verb in ("resume", "execute"):
        code, result = _x(tmp_path, pl, fake_acpx, verb, "--workspace", linked)
        assert code == 2 and result["error"]["code"] == "branch-mismatch", result
    code, result = _x(tmp_path, pl, fake_acpx, "resume", historical=False)
    assert code == 0 and result["run_id"] == latest["run_id"] and "worktree" not in result
    assert not fake_acpx["log"].exists()


def test_race(setup, linked, tmp_path, fake_acpx):
    from concurrent.futures import ThreadPoolExecutor

    pl = setup()
    second = tmp_path / "second"
    git(tmp_path / "primary", "worktree", "add", "-b", "second", second)
    marker = tmp_path / "hold-worker"
    marker.touch()

    def launch(path):
        return _x(
            tmp_path,
            pl,
            fake_acpx,
            "execute",
            "--controller",
            "agent",
            "--workspace",
            path,
            "--require-linked-worktree",
            env={"FAKE_WORKER_PAUSE": str(marker)},
        )

    results = []
    try:
        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(launch, [linked, second]))
    finally:
        marker.unlink()
        for code, result in results:
            if code == 0:
                _wait_dead(result["receipt"]["pid"])
    assert sorted(code for code, _ in results) == [0, 2], results
    winner, loser = (linked, second) if results[0][0] == 0 else (second, linked)
    assert X._controller_doc(pl.run)["worktree"]["root"] == str(winner)
    code, error = _x(tmp_path, pl, fake_acpx, "resume", "--workspace", loser)
    assert code == 2 and "worktree-mismatch" in str(error), error


def test_guarded_fence(setup, linked):
    from momotron_lib import observer_control as control
    from momotron_lib.errors import MomoError
    from momotron_lib.worktree import verify

    run = setup().run
    with X._controller_lock(run):
        verify(run, linked, require=True)
    stopped = control.stop(run)
    path = run.path / "controller.json"
    before = path.read_bytes()
    git(linked, "switch", "-c", "unexpected")
    with pytest.raises(MomoError) as failure:
        control.resume(run, {}, stopped["generation"], linked)
    assert failure.value.code == "branch-mismatch"
    assert path.read_bytes() == before
    git(linked, "switch", "delivery")
    assert control.resume(run, {}, stopped["generation"], linked)["generation"] == stopped["generation"] + 1


def test_missing_evidence(setup, linked, tmp_path, fake_acpx):
    pl = setup()
    code, launch = _x(
        tmp_path,
        pl,
        fake_acpx,
        "execute",
        "--workspace",
        linked,
        "--controller",
        "native",
        "--wait",
        "--require-linked-worktree",
    )
    assert code == 0, launch
    path = pl.run.path / "controller.json"
    original = path.read_bytes()
    doc = X._controller_doc(pl.run)
    del doc["worktree"]
    X._write_controller_doc(pl.run, doc)
    code, error = _x(tmp_path, pl, fake_acpx, "resume")
    assert code == 2 and "worktree-unavailable" in str(error), error
    path.write_bytes(original)
    receipt = pl.run.path / "controller" / launch["receipt"]["launch_id"] / "receipt.json"
    receipt.write_text("{}")
    code, error = _x(tmp_path, pl, fake_acpx, "resume")
    assert code == 2 and "worktree-unavailable" in str(error), error
    assert path.read_bytes() == original
    # The current native receipt still attests opt-in even if both other copies are lost.
    X._write_controller_doc(pl.run, doc)
    code, error = _x(tmp_path, pl, fake_acpx, "resume")
    assert code == 2 and "worktree-unavailable" in str(error), error


def test_worker_ref_change(setup, linked):
    from momotron_lib.errors import MomoError
    from momotron_lib.worktree import verify

    pl = setup()
    with X._controller_lock(pl.run):
        verify(pl.run, linked, require=True)
    ctl = X.Controller(pl, linked, None)
    decision = ctl.controller_step()["decision"]
    ctl.worker = lambda packet: pytest.fail("worker started")
    git(linked, "switch", "-c", "changed")
    with pytest.raises(MomoError) as failure:
        ctl.dispatch(decision["attempt"])
    assert failure.value.code == "branch-mismatch"


@pytest.mark.parametrize("location", ["primary", "nested", "detached", "plain"])
def test_ordinary_launch(setup, linked, tmp_path, fake_acpx, location):
    pl = setup()
    if location == "detached":
        git(linked, "switch", "--detach")
    path = {
        "primary": tmp_path / "primary",
        "nested": linked / "nested",
        "plain": tmp_path,
        "detached": linked,
    }[location]
    code, out = _x(tmp_path, pl, fake_acpx, "execute", "--controller", "agent", "--workspace", path, "--wait")
    assert code in (0, 12), out
    assert "worktree" not in out["receipt"]
    assert "worktree" not in X._controller_doc(pl.run)
    assert str(path) in fake_acpx["log"].read_text()


def test_local_check(run_cli, linked, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("GIT_WORK_TREE", str(tmp_path / "primary"))
    code, result = run_cli("graph", "worktree-check", "--workspace", linked / "nested")
    assert code == 0, result
    assert result["root"] == str(linked)
    assert result["ref"] == "refs/heads/delivery"
    assert Path(result["git_dir"]).parent == tmp_path / "primary" / ".git" / "worktrees"
    assert not (tmp_path / ".momotron").exists()
    code, error = run_cli("graph", "list", "--require-linked-worktree")
    assert code == 2, error


def test_independent_runs(setup, linked, tmp_path, fake_acpx):
    from concurrent.futures import ThreadPoolExecutor

    other = tmp_path / "peer"
    git(tmp_path / "primary", "worktree", "add", "-b", "peer", other)
    shutil.copytree(linked / "docs", other / "docs")
    jobs = []
    for path in (linked, other):
        pl = setup(plans_root=path.name.replace(" ", "-") + "-plans")
        adapter = dict(fake_acpx, log=tmp_path / (path.name + ".log"))
        jobs.append((pl, path, adapter))

    def execute(job):
        pl, path, adapter = job
        return _x(
            tmp_path,
            pl,
            adapter,
            "execute",
            "--controller",
            "native",
            "--workspace",
            path,
            "--require-linked-worktree",
            "--wait",
        )

    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(execute, jobs))
    assert all(code == 0 for code, _ in results), results
    receipts = [out["receipt"]["worktree"] for _, out in results]
    assert receipts[0]["store_uuid"] != receipts[1]["store_uuid"]
    assert receipts[0]["identity_sha256"] != receipts[1]["identity_sha256"]
    for index, (pl, path, adapter) in enumerate(jobs):
        assert str(path) in adapter["log"].read_text()
        code, result = _x(tmp_path, pl, adapter, "resume")
        assert code == 0 and result["worktree"] == receipts[index], result
        code, error = _x(tmp_path, pl, adapter, "resume", "--workspace", jobs[1 - index][1])
        assert code == 2 and "worktree-mismatch" in str(error), error


def test_project_moves_with_store(setup, linked, tmp_path, fake_acpx, run_cli):
    from momotron_lib.worktree import verify

    project = tmp_path / "exec project"
    git(tmp_path / "primary", "worktree", "move", linked, project)
    pl = setup(backend="edn")
    with X._controller_lock(pl.run):
        verify(pl.run, project, require=True)
    moved = tmp_path / "relocated"
    relative = pl.run.plan.path.relative_to(project)
    git(tmp_path / "primary", "worktree", "move", project, moved)
    try:
        code, error = run_cli("graph", "resume", moved / relative, "--project", moved)
        assert code == 2 and "worktree-moved" in str(error), error
    finally:
        git(tmp_path / "primary", "worktree", "move", moved, project)
