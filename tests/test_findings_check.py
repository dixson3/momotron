# Copyright (c) 2026 James Dixson (dixson3). MIT License.
"""The bundled `findings-check` tool routes a validation round: accept once no open finding is
blocking and every review accepts; a missing or unknown severity fails the check (no route)."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = [pytest.mark.req("REQ-MOMO-014")]

SCRIPT = Path(__file__).resolve().parents[1] / "skills/momotron/tools/scripts/findings_check.py"


def finding(severity: str | None = "nonblocking", disposition: str = "open") -> dict:
    f = {"subject": "api", "text": "worry", "disposition": disposition}
    if severity is not None:
        f["severity"] = severity
    return f


def check(tmp_path: Path, *reviews: tuple[str, list]) -> tuple[int, dict]:
    doc = {"reviews": [{"role": f"r{i}", "verdict": v, "findings": fs} for i, (v, fs) in enumerate(reviews)]}
    f = tmp_path / "findings.json"
    f.write_text(json.dumps(doc))
    p = subprocess.run([sys.executable, str(SCRIPT), "--findings", str(f)], capture_output=True, text=True)
    return p.returncode, json.loads(p.stdout)


def test_accepting_reviews_with_only_nonblocking_findings_route_accept(tmp_path):
    code, out = check(tmp_path, ("accept", [finding(), finding()]), ("accept", [finding()]))
    assert code == 0 and out["route"] == "accept"
    assert (out["open"], out["blocking"], out["notes"]) == (3, 0, 3)


def test_one_open_blocking_finding_routes_revise(tmp_path):
    code, out = check(tmp_path, ("accept", [finding(), finding("blocking")]), ("accept", []))
    assert code == 0 and out["route"] == "revise"
    assert (out["blocking"], out["notes"]) == (1, 0)


def test_a_resolved_blocking_finding_does_not_block(tmp_path):
    code, out = check(tmp_path, ("accept", [finding("blocking", "fixed")]), ("accept", []))
    assert code == 0 and out["route"] == "accept" and out["blocking"] == 0


def test_a_revise_verdict_routes_revise_without_findings(tmp_path):
    code, out = check(tmp_path, ("accept", []), ("revise", [finding()]))
    assert code == 0 and out["route"] == "revise" and out["notes"] == 0


@pytest.mark.parametrize("severity", [None, "minor", ""])
def test_a_missing_or_unknown_severity_fails_the_check(tmp_path, severity):
    code, out = check(tmp_path, ("accept", [finding(severity)]), ("accept", []))
    assert code == 1 and out["ok"] is False
    assert any("severity must be one of" in p for p in out["problems"])


def test_an_unreadable_findings_file_fails_the_check(tmp_path):
    f = tmp_path / "findings.json"
    f.write_text("{not json")
    p = subprocess.run([sys.executable, str(SCRIPT), "--findings", str(f)], capture_output=True, text=True)
    assert p.returncode == 1 and json.loads(p.stdout)["ok"] is False
