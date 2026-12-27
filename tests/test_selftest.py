"""Exercise the self-test report and the entry point's isolation (REQ-MOMO-012)."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from conftest import ROOT, SKILL

pytestmark = pytest.mark.req("REQ-MOMO-012")


def user_site(tmp_path: Path, site: Path) -> dict:
    config = tmp_path / "config" / "momotron"
    config.mkdir(parents=True)
    (config / "config.json").write_text(
        json.dumps({"schema_version": 1, "pim": {"site": str(site), "store": "edn"}})
    )
    return {
        **{k: v for k, v in os.environ.items() if not k.startswith("MOMOTRON_")},
        "XDG_CONFIG_HOME": str(config.parent),
        "TMPDIR": str(tmp_path),
    }


def selftest(tmp_path: Path, site: Path, backend: str, *args: str) -> tuple[int, dict]:
    env = user_site(tmp_path, site)
    env.update(MOMOTRON_PYTHON="missing-interpreter", FAKE_GRAPH_FAIL="design", FAKE_CONTROLLER_PAUSE="bad")
    proc = subprocess.run(
        [sys.executable, str(SKILL / "scripts" / "momotron.py"), "selftest", "--backend", backend, *args],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=300,
    )
    assert proc.stdout, proc.stderr
    return proc.returncode, json.loads(proc.stdout)


@pytest.mark.parametrize("backend", ["edn", "ladybug"])
def test_checkout_reports_every_check(tmp_path, pim_binding, backend):
    from momotron_lib.verbs_selftest import _owners

    site = Path(pim_binding.__file__).parents[1]
    code, report = selftest(tmp_path, site, backend, "--keep")
    assert code == 0, [c for c in report["checks"] if not c["ok"]]
    assert report["result"] == "ok"
    assert report["skill_root"] == str(SKILL)
    assert report["source_revision"] == pim_binding.capabilities()["build"]["source_revision"]
    checks = {c["name"]: c for c in report["checks"]}
    expected = {
        "binding",
        "init",
        "new",
        "plan start",
        "planning",
        "run",
        "native controller",
        "publish",
        "absolute_paths",
        "findings",
        "verify",
        "inspect",
        "restore",
        "store DSN",
    }
    assert checks.keys() == {f"{backend}: {name}" for name in expected} | {
        "no pim-owner remains",
        "no pim executable used",
        *(["edn: no pim-owner"] if backend == "edn" else []),
    }
    assert all(c["ok"] for c in checks.values())
    assert Path(checks[f"{backend}: binding"]["detail"]["file"]).parents[1] == site
    assert _owners(Path(report["scratch"])) == []


def test_binding_unavailable(tmp_path):
    site = tmp_path / "empty"
    site.mkdir()
    code, report = selftest(tmp_path, site, "edn")
    assert code == 1 and report["result"] == "failed"
    check = next(c for c in report["checks"] if not c["ok"])
    assert check["name"] == "edn: binding"
    assert check["detail"]["error"]["code"] == "pim-unavailable"
    assert not list(tmp_path.glob("momotron-selftest-*"))


def test_binding_missing_capability(tmp_path, pim_binding):
    package = tmp_path / "stub" / "pim"
    package.mkdir(parents=True)
    manifest = pim_binding.capabilities()
    missing = next(iter(manifest["capabilities"]))
    del manifest["capabilities"][missing]
    (package / "__init__.py").write_text(
        f"class PimError(Exception): pass\ndef doc_run_start(): pass\ndef capabilities(): return {manifest!r}\n"
    )
    code, report = selftest(tmp_path, package.parent, "edn")
    assert code == 1 and report["result"] == "failed"
    check = next(c for c in report["checks"] if not c["ok"])
    assert check["name"] == "edn: binding"
    assert missing in str(check["detail"]["problems"])
    assert all(c["name"] != "edn: run" for c in report["checks"])


def test_worker_failure_runs_later_checks(tmp_path, monkeypatch, pim_binding, run_cli):
    from momotron_lib import verbs_selftest as verb

    site = Path(pim_binding.__file__).parents[1]
    monkeypatch.setenv("MOMOTRON_PIM_SITE", str(site))
    monkeypatch.setattr(verb.tempfile, "tempdir", str(tmp_path))
    sandbox = verb._sandbox_env

    def fail_design(base):
        return {**sandbox(base), "FAKE_GRAPH_FAIL": "design"}

    monkeypatch.setattr(verb, "_sandbox_env", fail_design)
    code, report = run_cli("selftest", "--project", tmp_path, "--backend", "edn")
    assert code == 1 and report["result"] == "failed"
    checks = {c["name"]: c for c in report["checks"]}
    assert not checks["edn: run"]["ok"], report
    assert {"edn: publish", "edn: verify", "edn: inspect", "edn: restore"} <= checks.keys()
    assert checks["no pim-owner remains"]["ok"]
    assert not list(tmp_path.glob("momotron-selftest-*"))


@pytest.mark.parametrize(
    ("args", "message"),
    [
        (("--continue-from", "HEAD"), "needs --checkout"),
        (
            ("--continue-from", "refs/tags/no-such-selftest-revision", "--checkout", str(ROOT)),
            "does not resolve",
        ),
    ],
)
def test_continuation_usage_error(tmp_path, run_cli, args, message):
    code, report = run_cli("selftest", "--project", tmp_path, *args)
    assert code == 2
    assert report["error"]["code"] == "usage"
    assert message in report["error"]["message"]
