"""Proportionate review policy in the shipped review roles (REQ-MOMO-014.g1)."""

import pytest
from conftest import ROOT, SKILL

pytestmark = pytest.mark.req("REQ-MOMO-014")
ROLES = [
    SKILL / "processes" / "planning-review" / "agents" / "red-team.md",
    SKILL / "agents" / "reviewer.md",
]


@pytest.mark.parametrize("role", ROLES, ids=lambda p: p.parent.parent.name + "/" + p.name)
def test_review_roles_classify_findings_and_bound_the_loop(role):
    text = role.read_text()
    for term in ("BLOCKING", "NONBLOCKING", "DEFERRED", "reproducible failure", "minimum fix"):
        assert term in text, term
    assert "duplicates an independent check" in text
    assert "one fresh review" in text and "operator" in text
    assert "real safety failure" in text


def test_red_team_routes_revise_only_for_blocking_concerns():
    text = ROLES[0].read_text()
    assert "pass` only when no\nBLOCKING concern remains" in text
    assert "high-severity concern remains" not in text


def test_policy_is_documented():
    assert "BLOCKING" in (SKILL / "SKILL.md").read_text()
    assert "**.g1** Review findings are proportionate" in (ROOT / "SPEC.md").read_text()
    assert "**Proportionate review.**" in (ROOT / "docs" / "architecture.md").read_text()
