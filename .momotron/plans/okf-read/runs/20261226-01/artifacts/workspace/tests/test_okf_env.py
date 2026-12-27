"""Prime the optional integration cache explicitly with `uv run --no-project -m tests.test_okf_env`."""

import os
import shutil
import sys
from pathlib import Path

from skills.momotron.scripts.momotron_lib import okf_env
from skills.momotron.scripts.momotron_lib.cli import main

CACHE = Path(__file__).resolve().parents[1] / ".pytest_cache" / "okf-uv"


if __name__ == "__main__":
    os.environ["UV_CACHE_DIR"] = str(CACHE)
    sys.exit(main(["okf", "setup"]))


import pytest  # noqa: E402

pytestmark = pytest.mark.req("REQ-MOMO-020")


def test_cold(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("UV_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setenv("UV_OFFLINE", "1")
    monkeypatch.setenv("UV_PYTHON_DOWNLOADS", "never")
    monkeypatch.setenv("PYTHONPATH", str(tmp_path))
    monkeypatch.setenv("UV_PYTHON", "/invalid")
    (tmp_path / "yaml.py").write_text('__version__ = "6.0.5"')
    (tmp_path / "uv.toml").write_text("invalid config")
    assert main(["okf", "preflight"]) == 2
    assert "setup-required" in capsys.readouterr().out
    assert main(["okf", "setup"]) == 2


def test_relocated(tmp_path, monkeypatch):
    if not CACHE.is_dir():
        pytest.skip("Prime optional integration fixture with uv run -m tests.test_okf_env")
    monkeypatch.setenv("UV_CACHE_DIR", str(CACHE))
    monkeypatch.setenv("UV_OFFLINE", "1")
    monkeypatch.setenv("PYTHONPATH", str(tmp_path))
    monkeypatch.chdir(tmp_path)
    script = tmp_path / "probe.py"
    shutil.copyfile(okf_env.SCRIPT, script)
    shutil.copyfile(str(okf_env.SCRIPT) + ".lock", str(script) + ".lock")
    monkeypatch.setattr(okf_env, "SCRIPT", script)
    (tmp_path / "yaml.py").write_text("raise RuntimeError")
    (tmp_path / "uv.toml").write_text("invalid config")
    before = {file: file.read_bytes() for file in tmp_path.iterdir()}
    assert okf_env.probe() == {"result": "ok", "available": True, "version": "6.0.5", "code": "ready"}
    assert before == {file: file.read_bytes() for file in tmp_path.iterdir()}
