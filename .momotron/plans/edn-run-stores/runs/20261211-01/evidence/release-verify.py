#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""Release verification for plan edn-run-stores (issue `release`).

Installs the skill and the CLI under a scratch HOME, then:

1. EDN: a fresh project starts, plans, executes with the fake acpx worker, publishes, verifies,
   inspects and restores a run on the default (EDN) backend.
2. Ladybug: a run started with `graph start` by Momotron 108364d (from `git archive`) is planned,
   executed with the fake worker and published by the new code.
3. The `pim` CLI on PATH serves the same manifest digest as the binding.

Usage: release-verify.py <momotron checkout> <pim-py site dir> [--keep]
Prints one JSON report; exit 0 when every check passed.

MIT, Copyright (c) 2026 James Dixson.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

OLD_REV = "108364d"
ACCEPT = {"status": "succeeded", "summary": "ok", "outputs": {"verdict": "accept", "findings": []}}
checks: list[dict] = []


def check(name: str, ok: bool, detail: object = None) -> bool:
    checks.append({"check": name, "ok": bool(ok), **({"detail": detail} if detail is not None else {})})
    return bool(ok)


def sh(argv: list, env: dict, cwd: Path, timeout: int = 900) -> subprocess.CompletedProcess:
    return subprocess.run([str(a) for a in argv], env=env, cwd=str(cwd), capture_output=True, text=True, timeout=timeout)


class Momo:
    """One momotron entry point (the installed skill script, the installed CLI or an old tree)."""

    def __init__(self, argv: list, env: dict, project: Path):
        self.argv, self.env, self.project = argv, env, project

    def __call__(self, *args, env: dict | None = None) -> tuple[int, dict]:
        scope = [] if args[:1] == ("version",) else ["--project", self.project]  # version takes none
        p = sh([*self.argv, *args, *scope], {**self.env, **(env or {})}, self.project)
        try:
            return p.returncode, json.loads(p.stdout)
        except ValueError:
            return p.returncode, {"stdout": p.stdout[-800:], "stderr": p.stderr[-800:]}


def owners(marker: str) -> list[str]:
    p = subprocess.run(["ps", "-axo", "pid=,command="], capture_output=True, text=True, check=True)
    return [line for line in p.stdout.splitlines() if "pim-owner" in line and marker in line]


def plan_loop(momo: Momo, plan: str) -> dict:
    """The foreground planning loop with accepting review doubles."""
    out: dict = {}
    for _ in range(12):
        _, out = momo("graph", "plan-next", plan)
        if out.get("result") != "work-ready" or out.get("kind") == "revision":
            return out
        Path(out["packet"]["result_path"]).write_text(json.dumps(ACCEPT))
        code, sub = momo("graph", "plan-submit", plan, "--attempt", out["attempt"])
        if code != 0:
            return sub
    return out


def run_meta(project: Path, plan: str) -> tuple[Path, dict]:
    """The latest run directory of a plan and its run.json (an empty store record if unreadable)."""
    missing = {"store": {"dsn": None, "store_uuid": None}}
    try:
        run_dir = sorted((project / ".momotron" / "plans" / plan / "runs").iterdir())[-1]
    except (OSError, IndexError):
        return project, missing
    try:
        return run_dir, json.loads((run_dir / "run.json").read_text())
    except (OSError, ValueError):
        return run_dir, missing


def execute_and_publish(momo: Momo, plan: str, ws: Path, label: str) -> dict:
    code, out = momo("run", plan, "--workspace", ws)
    check(f"{label}: run completes with the fake worker", code == 0 and out.get("result") == "completed", {"exit": code, "result": out.get("result"), "error": out.get("error")})
    code, pub = momo("graph", "publish", plan, "--workspace", ws)
    check(f"{label}: publish", code == 0 and pub.get("outcome") == "completed", {"exit": code, "outcome": pub.get("outcome"), "error": pub.get("error")})
    return pub


def main() -> int:
    root, site = Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve()
    keep = "--keep" in sys.argv
    base = Path(tempfile.mkdtemp(prefix="momotron-release-")).resolve()
    home, xdg, ws, bindir = base / "home", base / "xdg", base / "target repo", base / "bin"
    for d in (home, xdg / "momotron", ws, bindir):
        d.mkdir(parents=True)
    real_home = Path.home()
    env = {k: v for k, v in os.environ.items() if k not in ("VIRTUAL_ENV", "PYTHONPATH") and not k.startswith("MOMOTRON_")}
    env.update(
        HOME=str(home),
        XDG_CONFIG_HOME=str(xdg),
        DO_NOT_TRACK="1",
        DISABLE_TELEMETRY="1",
        UV_CACHE_DIR=os.environ.get("UV_CACHE_DIR", str(real_home / ".cache" / "uv")),
        UV_PYTHON_INSTALL_DIR=os.environ.get("UV_PYTHON_INSTALL_DIR", str(real_home / ".local/share/uv/python")),
        UV_TOOL_DIR=str(home / ".local/share/uv/tools"),
        UV_TOOL_BIN_DIR=str(home / ".local/bin"),
        npm_config_cache=subprocess.run(["npm", "config", "get", "cache"], capture_output=True, text=True).stdout.strip(),
        FAKE_ACPX_LOG=str(base / "acpx.log"),
        PATH=f"{bindir}{os.pathsep}{os.environ['PATH']}",
    )
    # the supported way to select the binding: user config pim.site (no environment variable)
    (xdg / "momotron" / "config.json").write_text(json.dumps({"schema_version": 1, "pim": {"site": str(site)}}))
    fake = bindir / "acpx"
    target = root / "tests" / "fixtures" / "fake_acpx_graph.py"
    fake.write_text(f"#!{sys.executable}\nimport runpy\nrunpy.run_path({str(target)!r}, run_name='__main__')\n")
    fake.chmod(0o755)
    report: dict = {"momotron": subprocess.run(["git", "-C", str(root), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()}
    try:
        # ---- install the skill and the CLI under the scratch HOME
        add = sh(["npx", "-y", "--package=skills@1.8.1", "skills", "add", root, "--skill", "momotron", "-y", "--agent", "claude-code", "--copy", "--global"], env, base)
        skill = home / ".claude" / "skills" / "momotron"
        check("skill installed under the scratch HOME", add.returncode == 0 and (skill / "scripts" / "momotron.py").is_file(), (add.stdout + add.stderr)[-300:] if add.returncode else None)
        tool = sh(["uv", "tool", "install", "--quiet", "--from", root, "--with", "pydantic>=2,<3", "momotron"], env, base)
        cli_exe = home / ".local" / "bin" / "momotron"
        check("CLI installed under the scratch HOME", tool.returncode == 0 and cli_exe.is_file(), tool.stderr[-300:] if tool.returncode else None)
        skill_argv = ["uv", "run", "--no-project", "--quiet", skill / "scripts" / "momotron.py"]

        # ---- 1. EDN: a fresh project on the default backend
        proj = base / "fresh project"
        proj.mkdir()
        sh(["git", "init", "-q", proj], env, base)
        momo, cli = Momo(skill_argv, env, proj), Momo([cli_exe], env, proj)
        code, ver = momo("version")
        check("the installed skill runs from its own tree", code == 0 and ver.get("skill_root") == str(skill), ver.get("skill_root"))
        for m, label in ((momo, "skill"), (cli, "CLI")):
            code, b = m("graph", "binding")
            check(f"{label}: binding supported with EDN and Ladybug stores", code == 0 and b.get("supported") is True and b.get("stores") == {"edn": True, "ladybug": True}, {"stores": b.get("stores"), "error": b.get("error")})
        report["binding"] = {k: b.get(k) for k in ("contract", "manifest_sha256", "source_revision")}
        pim_cli = sh(["pim", "--json", "capabilities"], env, base)
        cli_sha = json.loads(pim_cli.stdout)["data"]["sha256"] if pim_cli.returncode == 0 else None
        check("the pim CLI on PATH serves the binding's manifest digest", cli_sha is not None and cli_sha == b.get("manifest_sha256"), {"cli": cli_sha, "binding": b.get("manifest_sha256"), "pim": shutil.which("pim", path=env["PATH"])})

        momo("init")
        momo("new", "fresh")
        code, out = momo("plan", "start", "fresh", "--actor", "operator")
        check("EDN: plan start returns the first review packet", code == 10 and out.get("kind") == "validation:review", {"exit": code, "error": out.get("error")})
        if out.get("packet"):
            Path(out["packet"]["result_path"]).write_text(json.dumps(ACCEPT))
            momo("graph", "plan-submit", "fresh", "--attempt", out["attempt"])
        done = plan_loop(momo, "fresh")
        check("EDN: the plan validates", done.get("state") == "validated", {k: done.get(k) for k in ("result", "state", "error")})
        run_dir, meta = run_meta(proj, "fresh")
        check("EDN: run.json records an edn: store", meta["store"]["dsn"] == f"edn:runs/{run_dir.name}/store/store.edn", meta["store"]["dsn"])
        execute_and_publish(momo, "fresh", ws, "EDN")
        files = sorted(p.name for p in (run_dir / "store").iterdir())
        check("EDN: the store directory holds only the store file and its lock", files == ["store.edn", "store.edn.lock"], files)
        check("EDN: no pim-owner was started", owners(str(base)) == [], owners(str(base)))
        code, ver = cli("graph", "verify", run_dir)
        check("EDN: verify (installed CLI)", code == 0 and ver.get("result") == "ok" and ver.get("problems") == [], {"exit": code, "error": ver.get("error")})
        code, ins = momo("graph", "inspect", run_dir)
        epics = {e["owner"]: e["closed"] for e in (ins.get("provenance") or {}).get("epics", [])}
        check("EDN: inspect traces the closed epic offline", code == 0 and epics == {"delivery": True} and str(ins["provenance"]["store"]).startswith("offline:"), {"exit": code, "epics": epics, "error": ins.get("error")})
        code, res = momo("graph", "restore", run_dir, "--dest", base / "restored edn")
        restored = Path(res.get("store", base / "missing"))
        check("EDN: restore imports a fork into a fresh EDN store", code == 0 and res.get("backend") == "edn" and res["import"]["forked"] is True and (restored / "store.edn").is_file(), {"exit": code, "error": res.get("error")})
        check("EDN: the restored store answers the same provenance", code == 0 and res["provenance"]["epics"] == ins["provenance"]["epics"])
        result_text = (run_dir / "result.edn").read_text()
        check("EDN: result.edn names the backend and a full archive", '"backend" "edn"' in result_text and '"from_genesis" true' in result_text)
        report["edn"] = {"run": run_dir.name, "store_bytes": (run_dir / "store" / "store.edn").stat().st_size, "graph": ins.get("graph")}

        # ---- 2. Ladybug: a run started by Momotron 108364d, continued by the new code
        old = base / "old momotron"
        old.mkdir()
        arch = subprocess.run(["git", "-C", str(root), "archive", OLD_REV], capture_output=True, check=True)
        subprocess.run(["tar", "-x", "-C", str(old)], input=arch.stdout, check=True)
        proj2 = base / "ladybug project"
        proj2.mkdir()
        sh(["git", "init", "-q", proj2], env, base)
        old_momo = Momo(["uv", "run", "--no-project", "--quiet", old / "skills" / "momotron" / "scripts" / "momotron.py"], env, proj2)
        old_momo("init")
        old_momo("new", "legacy")
        code, started = old_momo("graph", "start", "legacy")
        run2, meta2 = run_meta(proj2, "legacy") if code == 0 else (base, {"store": {"dsn": None, "store_uuid": None}})
        check(f"Ladybug: Momotron {OLD_REV} starts a run", code == 0 and meta2["store"]["dsn"] == f"ladybug:runs/{run2.name}/store", {"exit": code, "dsn": meta2["store"]["dsn"], "error": started.get("error")})
        new = Momo(skill_argv, env, proj2)
        code, resumed = new("resume", "legacy")
        check("Ladybug: the new code resumes the same store", code == 0 and resumed.get("store", {}).get("store_uuid") == meta2["store"]["store_uuid"] and resumed["store"].get("backend") == "ladybug", {"exit": code, "error": resumed.get("error")})
        done = plan_loop(new, "legacy")
        check("Ladybug: the plan validates under the new code", done.get("state") == "validated", {k: done.get(k) for k in ("result", "state", "error")})
        ws2 = base / "target repo 2"
        ws2.mkdir()
        execute_and_publish(new, "legacy", ws2, "Ladybug")
        check("Ladybug: run.json still records the ladybug: store", run_meta(proj2, "legacy")[1]["store"] == meta2["store"])
        check("Ladybug: result.edn names the backend", '"backend" "ladybug"' in (run2 / "result.edn").read_text() if (run2 / "result.edn").is_file() else False)
        code, ver = new("graph", "verify", run2)
        check("Ladybug: verify", code == 0 and ver.get("result") == "ok", {"exit": code, "error": ver.get("error")})
        check("Ladybug: no owner left running", owners(str(base)) == [], owners(str(base)))
        report["ladybug"] = {"run": run2.name, "started_by": OLD_REV}
    finally:
        for line in owners(str(base)):
            subprocess.run(["kill", line.split()[0]], check=False)
        if not keep:
            shutil.rmtree(base, ignore_errors=True)
    failed = [c for c in checks if not c["ok"]]
    print(json.dumps({**report, "passed": len(checks) - len(failed), "failed": failed, "checks": [c["check"] for c in checks], "scratch": str(base) if keep else None}, indent=1))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
