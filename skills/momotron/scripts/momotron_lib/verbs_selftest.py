"""Exercise the installed entry point and PIM binding in an isolated workspace."""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path
from typing import Any

from . import __version__, entry_argv, skill_root
from . import pim_backend as PB
from .cli import command
from .commands import common, load_config
from .errors import MomoError

PLAN = "selftest"
TIMEOUT = 180
ACCEPT = {"status": "succeeded", "summary": "ok", "outputs": {"verdict": "accept", "findings": []}}


def _args(parser) -> None:
    common(parser)
    parser.add_argument("--backend", choices=("edn", "ladybug", "all"), default="all")
    parser.add_argument("--keep", action="store_true", help="keep the scratch project and its evidence")


def _site(values: dict) -> Path | None:
    """Use the loaded package's site, including when PIM was importable on sys.path."""
    write_bytecode = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        pim = PB.binding(cfg_values=values)
    except MomoError:
        # Keep an explicit missing site so the isolated binding check reports its usual error.
        return PB.binding_site(cfg_values=values)
    finally:
        sys.dont_write_bytecode = write_bytecode
    file = getattr(pim, "__file__", None)
    return Path(file).resolve().parent.parent if file else PB.binding_site(cfg_values=values)


def _sandbox_env(base: Path) -> dict[str, str]:
    home, config, bin_dir, tmp = (base / name for name in ("home", "config", "bin", "tmp"))
    for folder in (home, config, bin_dir, tmp):
        folder.mkdir()
    acpx = bin_dir / "acpx"
    fake = skill_root() / "selftest" / "fake_acpx_graph.py"
    acpx.write_text(f'#!/bin/sh\nexec {shlex.quote(sys.executable)} {shlex.quote(str(fake))} "$@"\n')
    acpx.chmod(0o755)
    # An accidental CLI dependency fails even on machines that have a matching pim executable.
    pim = bin_dir / "pim"
    pim.write_text(f"#!/bin/sh\ntouch {shlex.quote(str(base / 'pim-cli-used'))}\nexit 127\n")
    pim.chmod(0o755)
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("MOMOTRON_", "FAKE_", "PYTHON", "GIT_")) and key != "VIRTUAL_ENV"
    }
    env.update(
        HOME=str(home),
        XDG_CONFIG_HOME=str(config),
        XDG_DATA_HOME=str(home / "data"),
        XDG_STATE_HOME=str(home / "state"),
        XDG_CACHE_HOME=str(home / "cache"),
        XDG_RUNTIME_DIR=str(tmp),
        TMPDIR=str(tmp),
        PYTHONDONTWRITEBYTECODE="1",
        FAKE_ACPX_LOG=str(base / "acpx.log"),
        PATH=f"{bin_dir}{os.pathsep}{os.environ.get('PATH', os.defpath)}",
    )
    return env


def _owners(base: Path) -> list[int]:
    """Find serving processes whose store directory belongs to this scratch tree."""
    ps = subprocess.run(["ps", "-axo", "pid=,args="], capture_output=True, text=True, check=True, timeout=10)
    scratch = str(base) + os.sep
    pids = []
    for line in ps.stdout.splitlines():
        pid, _, argv = line.strip().partition(" ")
        match = re.search(r"(?:^|/)pim-owner serve --store-dir (.+)", argv)
        if match and match[1].startswith(scratch):
            pids.append(int(pid))
    return pids


def _stop_owners(base: Path) -> None:
    for sig in (signal.SIGTERM, signal.SIGKILL):
        for pid in _owners(base):
            with suppress(ProcessLookupError):
                os.kill(pid, sig)
        deadline = time.monotonic() + 2
        while _owners(base) and time.monotonic() < deadline:
            time.sleep(0.05)


class Selftest:
    """Record the checks performed by one self-test invocation."""

    def __init__(self, base: Path, env: dict[str, str], site: Path | None):
        self.base = base
        self.env = env
        self.site = site
        self.argv = entry_argv()
        self.checks: list[dict[str, Any]] = []
        self.source_revision = None
        self.backend_seconds: dict[str, float] = {}
        self.user_cfg = Path(env["XDG_CONFIG_HOME"]) / "momotron" / "config.json"
        self.user_cfg.parent.mkdir()
        self.user_cfg.write_text(json.dumps({"schema_version": 1, "pim": self.pim_config()}))

    def pim_config(self) -> dict[str, str]:
        return {"site": str(self.site)} if self.site else {}

    def check(self, name: str, ok: bool, detail: Any) -> bool:
        self.checks.append({"name": name, "ok": ok, "detail": detail})
        return ok

    def invoke(self, project: Path, *args: str | Path) -> tuple[int, dict]:
        with subprocess.Popen(
            [*self.argv, *map(str, args), "--project", str(project)],
            cwd=project,
            env=self.env,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
        ) as process:
            try:
                stdout, stderr = process.communicate(timeout=TIMEOUT)
            except BaseException as exc:
                with suppress(ProcessLookupError):
                    os.killpg(process.pid, signal.SIGKILL)
                if isinstance(exc, subprocess.TimeoutExpired):
                    return 1, {"error": {"code": "timeout", "seconds": TIMEOUT}}
                raise
        try:
            out = json.loads(stdout)
        except ValueError:
            out = None
        if not isinstance(out, dict):
            return 1, {
                "error": {"code": "invalid-response", "stdout": stdout[-800:], "stderr": stderr[-800:]}
            }
        return process.returncode, out

    def step(
        self,
        label: str,
        project: Path,
        *args: str | Path,
        expected: int = 0,
        accept: Callable[[dict], bool] | None = None,
    ) -> tuple[bool, dict]:
        code, out = self.invoke(project, *args)
        ok = code == expected and (accept is None or accept(out))
        self.check(label, ok, {"exit": code, **out})
        return ok, out

    def binding(self, project: Path, backend: str) -> bool:
        code, out = self.invoke(project, "graph", "binding")
        self.source_revision = out.get("source_revision", self.source_revision)
        ok = code == 0 and out.get("supported") is True and (out.get("stores") or {}).get(backend) is True
        return self.check(
            f"{backend}: binding",
            ok,
            {
                key: out[key]
                for key in (
                    "file",
                    "source_revision",
                    "supported",
                    "stores",
                    "problems",
                    "store_problems",
                    "error",
                )
                if key in out
            },
        )

    def plan(self, project: Path, out: dict) -> bool:
        result_file = project / "accept.json"
        result_file.write_text(json.dumps(ACCEPT))
        for _ in range(12):
            if out.get("result") != "work-ready" or out.get("kind") == "revision" or not out.get("attempt"):
                break
            code, out = self.invoke(
                project, "graph", "plan-submit", PLAN, "--attempt", out["attempt"], "--result", result_file
            )
            if code != 0:
                break
            _, out = self.invoke(project, "graph", "plan-next", PLAN)
        return self.check(f"{project.name}: planning", out.get("state") == "validated", out)

    def run_and_check_archive(self, project: Path, workspace: Path, backend: str) -> None:
        label = project.name
        self.step(
            f"{label}: run",
            project,
            "run",
            PLAN,
            "--workspace",
            workspace,
            accept=lambda d: d.get("result") == "completed",
        )
        _, pub = self.step(
            f"{label}: publish",
            project,
            "graph",
            "publish",
            PLAN,
            "--workspace",
            workspace,
            accept=lambda d: d.get("outcome") == "completed",
        )
        for key in ("absolute_paths", "findings"):
            self.check(f"{label}: {key}", pub.get(key) == [], pub.get(key, "missing"))
        self.step(
            f"{label}: verify", project, "graph", "verify", PLAN, accept=lambda d: d.get("problems") == []
        )
        self.step(
            f"{label}: inspect",
            project,
            "graph",
            "inspect",
            PLAN,
            accept=lambda d: (
                {e["owner"]: e["closed"] for e in (d.get("provenance") or {}).get("epics", [])}
                == {"delivery": True}
            ),
        )
        self.step(
            f"{label}: restore",
            project,
            "graph",
            "restore",
            PLAN,
            "--dest",
            self.base / f"restored-{label}",
            accept=lambda d: d.get("backend") == backend and (d.get("import") or {}).get("forked") is True,
        )

    def fresh(self, backend: str) -> None:
        project, workspace = self.base / backend, self.base / f"workspace-{backend}"
        project.mkdir()
        workspace.mkdir()
        if not self.binding(project, backend):
            return
        ok, _ = self.step(f"{backend}: init", project, "init")
        if not ok:
            return
        config = {"schema_version": 1, "pim": {**self.pim_config(), "store": backend}}
        (project / ".momotron" / "config.json").write_text(json.dumps(config))
        ok, _ = self.step(f"{backend}: new", project, "new", PLAN)
        if not ok:
            return
        ok, out = self.step(
            f"{backend}: plan start", project, "plan", "start", PLAN, "--actor", "selftest", expected=10
        )
        run_id = out.get("run_id")
        if ok and self.plan(project, out):
            self.run_and_check_archive(project, workspace, backend)
        if run_id:
            run = project / ".momotron" / "plans" / PLAN / "runs" / run_id
            try:
                dsn = json.loads((run / "run.json").read_text())["store"]["dsn"]
            except (OSError, ValueError, KeyError, TypeError):
                dsn = None
            suffix = "/store.edn" if backend == "edn" else ""
            self.check(f"{backend}: store DSN", dsn == f"{backend}:runs/{run_id}/store{suffix}", dsn)
        if backend == "edn":
            owners = _owners(project) + _owners(self.base / "restored-edn")
            self.check("edn: no pim-owner", not owners, owners)


@command("selftest", "exercise the installed skill or CLI with the selected PIM binding", _args)
def cmd_selftest(args):
    started = time.monotonic()
    site = _site(load_config(args).values)
    base = Path(tempfile.mkdtemp(prefix="momotron-selftest-")).resolve()
    try:
        test = Selftest(base, _sandbox_env(base), site)
        for backend in ("edn", "ladybug") if args.backend == "all" else (args.backend,):
            start = time.monotonic()
            test.fresh(backend)
            test.backend_seconds[backend] = round(time.monotonic() - start, 3)
        owners = _owners(base)
        test.check("no pim-owner remains", not owners, owners)
        used = (base / "pim-cli-used").exists()
        test.check("no pim executable used", not used, {"called": used})
        return {
            "result": "ok" if all(check["ok"] for check in test.checks) else "failed",
            "version": __version__,
            "skill_root": str(skill_root()),
            "source_revision": test.source_revision,
            "seconds": round(time.monotonic() - started, 3),
            "backend_seconds": test.backend_seconds,
            "checks": test.checks,
            **({"scratch": str(base)} if args.keep else {}),
        }
    finally:
        try:
            _stop_owners(base)
        finally:
            if not args.keep:
                shutil.rmtree(base)
