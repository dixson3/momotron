"""Validation evidence and handoff documents (REQ-MOMO-012.d, REQ-MOMO-013)."""

import re

import pytest
from conftest import ROOT


@pytest.mark.req("REQ-MOMO-012")
def test_bootstrap_validation_records_commands_versions_counts_and_skips():
    text = (ROOT / "docs/validation/bootstrap.md").read_text()
    assert text.startswith("---\ntype: Evidence")
    for needle in (
        "uv run pytest",
        "uv run ruff check .",
        "npx -y skills@1.8.1 add",
        "uvx",
        "Python 3.13",
        "Python 3.12",
        "## Skipped or unverified",
        "acpx",
        "live",
    ):
        assert needle in text, needle
    assert re.search(r"\b\d{3} passed\b", text)
    for req in (f"REQ-MOMO-{n:03d}" for n in range(1, 14)):
        assert req in text, req


@pytest.mark.req("REQ-MOMO-014")
def test_planning_validation_records_baseline_results_acceptance_and_gaps():
    text = (ROOT / "docs/validation/configurable-planning.md").read_text()
    assert text.startswith("---\ntype: Evidence")
    for needle in (
        "## Baseline before any edit",
        "uv run pytest",
        "uv run ruff check .",
        "npx -y --package=skills@1.8.1 skills add",
        "uvx",
        "Python 3.12",
        "## Skipped or unverified",
        "test_planning_lifecycle_through_the_cli",
    ):
        assert needle in text, needle
    assert re.search(r"\b\d{3} passed\b", text)
    for area in (
        "Bootstrap",
        "Configurability",
        "Isolation",
        "Publication",
        "Review",
        "Authority",
        "Bounds",
        "Human input",
        "Research",
        "Product safety",
        "Durability",
        "Distribution",
    ):
        assert re.search(rf"^\| {area} \|", text, re.M), area


@pytest.mark.req("REQ-MOMO-013")
def test_handoff_reports_revisions_evidence_behaviour_limits_and_authorizations():
    text = (ROOT / "docs/handoff.md").read_text()
    assert text.startswith("---\ntype: Handoff")
    for heading in (
        "Execution outcome",
        "Installation state",
        "Operating the runner",
        "Remaining work and boundaries",
        "Historical records",
    ):
        assert re.search(rf"^## {heading}", text, re.M), heading
    assert "origin/main" in text and "yoshiko-flow" in text
    assert "plan-074-james-dixson-b204eb" in text
    assert "validation/bootstrap.md" in text
    assert "validation/configurable-planning.md" in text and "`run`" in text
    assert "validation/current-state.md" in text and "no authorization" in text
