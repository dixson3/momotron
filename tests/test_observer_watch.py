# Copyright (c) 2026 James Dixson (dixson3). MIT License.
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

from momotron_lib import observer_watch as watch


def test_gap_and_stalled_probe(setup, workspace, monkeypatch):
    from types import SimpleNamespace

    run = setup(backend="edn").run
    args = SimpleNamespace(workspace=str(Path(workspace).resolve()), tick_seconds=30, probe_seconds=5)
    monkeypatch.setattr(watch, "_clock", lambda: 100)
    generation = watch._control(run)["generation"]
    owner = watch._claim(run, args)
    assert owner["generation"] == generation
    sample = (100, {"run_id": run.run_id, "result": "ok", "cursor": ["first"]})
    owner = watch._publish(run, owner, sample, args, 100)
    monkeypatch.setattr(watch, "_clock", lambda: 1000)
    monkeypatch.setattr(watch.time, "time", lambda: -100)
    successor = watch._reconcile(run, owner, args)
    assert successor is not None and owner is not None
    assert successor["generation"] == generation
    assert successor["lease"]["epoch"] != owner["lease"]["epoch"]
    assert successor["gap"] and successor["decision"] == "unknown"
    assert watch._publish(run, owner, sample, args, 100) is None

    def hang(sender, *unused):
        os.setsid()
        time.sleep(3)

    start = time.monotonic()
    assert watch._live(args, run.plan, {}, start + 0.2, target=hang) is None
    assert time.monotonic() - start < 1
    failed = watch._publish(run, successor, None, args, 1000)
    assert failed is not None
    assert failed["cursor"] == ["first"] and failed["failure"]
    assert json.loads((run.path / "snapshot.json").read_text())["cursor"] == ["first"]
    monkeypatch.setattr(watch.time, "time", lambda: 999999)
    sample = (999999, {"run_id": run.run_id, "result": "ok", "cursor": ["first", "second"]})
    recovered = watch._publish(run, failed, sample, args, 1001)
    assert recovered is not None
    assert recovered["last_gap"] == {"start": 100, "end": 1001}
    assert json.loads((run.path / "snapshot.json").read_text())["status"]["new_attempts"] == ["second"]


def test_watch_race(setup, workspace):
    pl = setup(backend="edn")
    run = pl.run
    cli = Path(watch.__file__).resolve().parents[1] / "momotron.py"
    command = [
        sys.executable,
        str(cli),
        "graph",
        "watch",
        str(run.plan.path),
        "--run",
        run.run_id,
        "--workspace",
        str(workspace),
        "--tick-seconds",
        "0.3",
        "--probe-seconds",
        "2",
    ]
    env = {**os.environ, "PYTHONPATH": str(Path(pl.pim.__file__).resolve().parents[1])}
    children = []
    try:
        for _ in range(2):
            children.append(
                subprocess.Popen(
                    command,
                    cwd=run.plan.project_root,
                    env=env,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                )
            )
        deadline = time.monotonic() + 6
        path = run.path / "snapshot.json"
        while time.monotonic() < deadline and not path.exists():
            time.sleep(0.05)
        for child in children:
            if child.poll() is not None:
                out, err = child.communicate(timeout=1)
                assert "watch-busy" in out, (out, err)
        assert path.exists()
        assert sum(child.poll() is None for child in children) == 1
        sample = json.loads(path.read_text())
        assert sample["identity"] == watch._control(run)
        assert sample["status"]["run_id"] == run.run_id
        predecessor = next(child for child in children if child.poll() is None)
        predecessor.send_signal(signal.SIGSTOP)
        time.sleep(3.5)
        successor = subprocess.Popen(
            command,
            cwd=run.plan.project_root,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        children.append(successor)
        deadline = time.monotonic() + 6
        while time.monotonic() < deadline:
            current = json.loads(path.read_text())["identity"]
            if current["lease"]["pid"] == successor.pid:
                break
            time.sleep(0.05)
        else:
            raise AssertionError("successor did not publish its lease")
        assert current["lease"]["epoch"] != sample["identity"]["lease"]["epoch"]
        predecessor.send_signal(signal.SIGCONT)
        assert predecessor.wait(timeout=3) == 0
        assert json.loads(path.read_text())["identity"]["lease"]["pid"] == successor.pid
        from momotron_lib.observer_status import update_control

        update_control(run, current["generation"], stop=True)
        for child in children:
            child.wait(timeout=4)
    finally:
        for child in children:
            if child.poll() is None:
                child.kill()
            child.wait(timeout=3)
