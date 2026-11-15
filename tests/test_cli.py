"""Distribution basics (REQ-MOMO-002)."""
import re
import subprocess
from pathlib import Path

import pytest
from conftest import ROOT, SKILL, run_entry

FORBIDDEN = re.compile(r"\b(cargo|rustc|bd\s|beads|yoshiko|yf\s)", re.I)


@pytest.mark.req("REQ-MOMO-002")
def test_version_in_process(run_cli):
    code, out = run_cli("version")
    assert code == 0 and out["version"] == "0.1.0"
    assert Path(out["skill_root"]) == SKILL


@pytest.mark.req("REQ-MOMO-002")
def test_entry_script_runs_from_foreign_cwd(tmp_path):
    proc = run_entry(["version"], cwd=tmp_path, tmp_path=tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert '"version": "0.1.0"' in proc.stdout


@pytest.mark.req("REQ-MOMO-002")
def test_entry_script_declares_pep723_dependencies():
    text = (SKILL / "scripts" / "momotron.py").read_text()
    assert "# /// script" in text and "pyyaml" in text


@pytest.mark.req("REQ-MOMO-002")
def test_license_is_mit_2026_james_dixson():
    text = (ROOT / "LICENSE").read_text()
    assert text.startswith("MIT License") and "Copyright (c) 2026 James Dixson" in text


@pytest.mark.req("REQ-MOMO-002")
def test_runtime_tree_has_no_rust_or_beads_dependency():
    offenders = []
    for path in SKILL.rglob("*"):
        if path.is_file() and path.suffix in {".py", ".yaml", ".toml", ".sh", ".js"}:
            for i, line in enumerate(path.read_text().splitlines(), 1):
                if FORBIDDEN.search(line):
                    offenders.append(f"{path.relative_to(ROOT)}:{i}: {line.strip()}")
    assert not offenders, offenders
    assert not list(ROOT.glob("**/Cargo.toml"))


@pytest.mark.req("REQ-MOMO-002")
def test_no_runtime_file_outside_skill_tree():
    pkg = [p for p in ROOT.rglob("momotron_lib") if ".venv" not in p.parts]
    assert pkg == [SKILL / "scripts" / "momotron_lib"]


@pytest.mark.req("REQ-MOMO-002")
def test_ruff_clean():
    proc = subprocess.run(["uv", "run", "ruff", "check", "."], cwd=ROOT, capture_output=True, text=True)
    assert proc.returncode == 0, proc.stdout + proc.stderr
