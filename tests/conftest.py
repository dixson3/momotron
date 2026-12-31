import json
import os
import subprocess
import sys
from pathlib import Path
from typing import NoReturn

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

    def unavailable(why) -> NoReturn:  # pytest.fail / pytest.skip raise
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


# ------------------------------------------------- graph runtime fixtures (execute, record, e2e)


@pytest.fixture
def workspace(tmp_path) -> Path:
    """A target checkout with an ADR index and a guides index for the hook processes."""
    ws = tmp_path / "target repo"
    (ws / "docs" / "adr").mkdir(parents=True)
    (ws / "docs" / "guides").mkdir(parents=True)
    (ws / "docs/adr/0001-first.md").write_text("# 0001 First\n\nStatus: accepted\n")
    (ws / "docs/adr/README.md").write_text("# ADRs\n\n- [0001](0001-first.md)\n")
    (ws / "docs/guides/INDEX.md").write_text("# Guides\n\n- [Start](start.md)\n")
    (ws / "docs/guides/start.md").write_text("# Start\n")
    return ws


@pytest.fixture
def setup(pim_binding, tmp_path):
    """Make a validated graph run of the execute test plan
    (policy file written first) on the named store backend (default: the runtime's) with an open
    store and its planner; stores are closed at teardown."""
    from momotron_lib import graph_layout as G
    from momotron_lib import graph_planning as P
    from test_graph_execute import DOCS_MAY, EPIC_ADR, PLAN
    from test_graph_planning import AGENTS, drive
    from test_graph_policy import policy

    made = []

    def make(text=PLAN, pol=None, backend=None, plans_root=None, project=None):
        project = project or tmp_path / "exec project"
        (project / ".momotron").mkdir(parents=True, exist_ok=True)
        (project / ".momotron" / "policy.json").write_text(json.dumps(pol or policy(EPIC_ADR, DOCS_MAY)))
        if plans_root is not None:
            (project / ".momotron/config.json").write_text(json.dumps({"plans_root": plans_root}))
        pd = G.create_plan(project, "exec")
        pd.plan_file.write_text(text)
        run = pd.run(G.start(pd, pim_binding, backend=backend)["run_id"])
        cm = G.open_run_store(pim_binding, run)
        made.append(cm)
        pl = P.Planner(run, pim_binding, cm.__enter__())
        assert drive(pl, AGENTS)["state"] == "validated"
        return pl

    yield make
    for cm in made:
        cm.__exit__(None, None, None)


@pytest.fixture
def fake_acpx(tmp_path):
    """The packaged fake acpx in a bin dir, with its log and db."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    executable = bin_dir / "acpx"
    target = SKILL / "selftest" / "fake_acpx_graph.py"
    executable.write_text(
        f"#!{sys.executable}\nimport runpy\nrunpy.run_path({str(target)!r}, run_name='__main__')\n"
    )
    executable.chmod(0o755)
    log = tmp_path / "acpx.log"
    return {"bin": bin_dir, "log": log, "db": Path(str(log) + ".db.json")}
