import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SKILL = ROOT / "skills" / "momotron"
sys.path.insert(0, str(SKILL / "scripts"))


@pytest.fixture
def run_cli(tmp_path, monkeypatch):
    """Invoke the CLI in-process; returns (exit_code, payload)."""
    import json

    from momotron_lib.cli import main

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))

    def _run(*argv, capsys=None):
        import contextlib
        import io

        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = main([str(a) for a in argv])
        return code, json.loads(buf.getvalue())

    return _run


def entry_script_env(tmp_path) -> dict:
    env = {k: v for k, v in os.environ.items() if k not in ("VIRTUAL_ENV", "PYTHONPATH")}
    env["XDG_CONFIG_HOME"] = str(tmp_path / "xdg")
    return env


def run_entry(args, cwd, tmp_path):
    return subprocess.run(
        ["uv", "run", "--no-project", "--quiet", str(SKILL / "scripts" / "momotron.py"), *args],
        cwd=cwd, capture_output=True, text=True, env=entry_script_env(tmp_path), timeout=300,
    )


@pytest.fixture(scope="session")
def browser():
    """A real headless browser: bundled Playwright Chromium, else installed Chrome."""
    sync = pytest.importorskip("playwright.sync_api")
    pw = sync.sync_playwright().start()
    br = None
    errors = []
    for kwargs in ({}, {"channel": "chrome"}):
        try:
            br = pw.chromium.launch(headless=True, **kwargs)
            break
        except Exception as e:  # noqa: BLE001 - report every launch failure
            errors.append(str(e).splitlines()[0])
    if br is None:
        pw.stop()
        pytest.skip(f"no browser available for Playwright: {errors}")
    yield br
    br.close()
    pw.stop()


ARTIFACTS = ROOT / "test-artifacts"


def record_evidence(name: str, data) -> None:
    """Write certification evidence for docs/validation/bootstrap.md (gitignored)."""
    import json as _json

    ARTIFACTS.mkdir(exist_ok=True)
    (ARTIFACTS / f"{name}.json").write_text(_json.dumps(data, indent=1, default=str))


class Momo:
    """Drive the CLI as a separate process, exactly as an agent session would."""

    def __init__(self, script, cwd, env, offline=False):
        self.script, self.cwd, self.env, self.offline = script, cwd, env, offline
        self.calls = 0

    def __call__(self, *args, expect=None):
        import json as _json

        cmd = ["uv", "run", "--no-project", "--quiet", *(["--offline"] if self.offline else []),
               str(self.script), *map(str, args)]
        p = subprocess.run(cmd, cwd=self.cwd, env=self.env, capture_output=True, text=True, timeout=300)
        self.calls += 1
        try:
            out = _json.loads(p.stdout)
        except ValueError:
            raise AssertionError(f"non-JSON output for {args}: {p.stdout!r} {p.stderr!r}") from None
        if expect is not None:
            assert p.returncode == expect, (args, p.returncode, out)
        return p.returncode, out
