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
        cwd=cwd,
        capture_output=True,
        text=True,
        env=entry_script_env(tmp_path),
        timeout=300,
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

        cmd = [
            "uv",
            "run",
            "--no-project",
            "--quiet",
            *(["--offline"] if self.offline else []),
            str(self.script),
            *map(str, args),
        ]
        p = subprocess.run(cmd, cwd=self.cwd, env=self.env, capture_output=True, text=True, timeout=300)
        self.calls += 1
        try:
            out = _json.loads(p.stdout)
        except ValueError:
            raise AssertionError(f"non-JSON output for {args}: {p.stdout!r} {p.stderr!r}") from None
        if expect is not None:
            assert p.returncode == expect, (args, p.returncode, out)
        return p.returncode, out


# ------------------------------------------------------------------ PIM backend (optional)


def _pim_checkout() -> Path | None:
    """MOMOTRON_PIM_CHECKOUT, else a sibling `pim` checkout of this repository's parent."""
    env = os.environ.get("MOMOTRON_PIM_CHECKOUT")
    cands = [Path(env)] if env else [ROOT.parent / "pim", ROOT.parent.parent / "pim"]
    for c in cands:
        if (c / "crates" / "pim-py" / "scripts" / "build_native.py").is_file():
            return c.resolve()
    return None


@pytest.fixture(scope="session")
def pim_binding():
    """The `pim` binding for PIM-backed tests: MOMOTRON_PIM_SITE, an importable `pim`, or the
    checkout's unpacked wheel (`<checkout>/target/pim-py/site`). Building that wheel (PIM's
    build_native.py, a Rust build) happens only when MOMOTRON_PIM_BUILD=1. Skips cleanly when no
    binding can be found; set MOMOTRON_PIM_REQUIRE=1 to fail instead."""
    from momotron_lib import pim_backend as PB
    from momotron_lib.errors import MomoError

    def unavailable(why):
        if os.environ.get("MOMOTRON_PIM_REQUIRE") == "1":
            pytest.fail(f"PIM binding required but unavailable: {why}")
        pytest.skip(f"PIM binding unavailable: {why}")

    checkout = _pim_checkout()
    try:
        return PB.binding(cfg_values={"pim": {"checkout": str(checkout)}} if checkout else None)
    except MomoError as e:
        if checkout is None or os.environ.get("MOMOTRON_PIM_BUILD") != "1":
            unavailable(f"{e.message} (set MOMOTRON_PIM_BUILD=1 to build it from a PIM checkout)")
    try:
        return PB.binding(PB.build_binding(checkout))
    except MomoError as e:
        unavailable(f"{e.message}: {e.detail.get('log', '')[-500:]}")
