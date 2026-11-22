"""Check that the handoff leads to executable checks and retained acceptance evidence."""

import ast
import json
import re
from urllib.parse import unquote, urlsplit

import pytest
from conftest import ROOT

DOCS = ROOT / "docs"
HANDOFF = DOCS / "handoff.md"
VALIDATION = DOCS / "validation"
REPORT = VALIDATION / "current-state.md"


def local_links(document):
    targets = set()
    for link in re.findall(r"\[[^\]]*\]\(([^)\s]+)\)", document.read_text()):
        url = urlsplit(link)
        if url.path and not url.scheme and not url.netloc:
            targets.add((document.parent / unquote(url.path)).resolve())
    return targets


@pytest.mark.req("REQ-MOMO-013")
def test_handoff_links_to_architecture_and_verifiable_evidence():
    assert {DOCS / "architecture.md", REPORT} <= local_links(HANDOFF)
    documents = [HANDOFF, *VALIDATION.glob("*.md"), *DOCS.glob("plans/*/plan.md")]
    for document in documents:
        for target in local_links(document):
            assert target.is_file(), f"{document}: missing {target}"


@pytest.mark.req("REQ-MOMO-012")
@pytest.mark.parametrize("document", [VALIDATION / "bootstrap.md", VALIDATION / "configurable-planning.md"])
def test_validation_commands_reference_existing_tests(document):
    commands = re.findall(r"^uv run --frozen pytest (.+)$", document.read_text(), re.M)
    assert commands, document
    for command in commands:
        selectors = [word for word in command.split() if word.startswith("tests/")]
        assert selectors, command
        for selector in selectors:
            module, _, name = selector.partition("::")
            path = ROOT / module
            assert path.is_file(), selector
            if name:
                functions = ast.parse(path.read_text()).body
                assert any(isinstance(node, ast.FunctionDef) and node.name == name for node in functions), (
                    selector
                )


@pytest.mark.req("REQ-MOMO-013")
def test_acceptance_evidence_records_completed_run_and_skipped_live_evaluation():
    evidence = local_links(REPORT)
    ledgers = [path for path in evidence if path.name == "state.json"]
    assert len(ledgers) == 1
    run = json.loads(ledgers[0].read_text())["runs"]["product"]
    assert run["status"] == "completed"
    for task in ("probe-fix", "final-acceptance"):
        result = ledgers[0].parent / "attempts" / f"product@{task}#1" / "result.json"
        assert result in evidence
        assert json.loads(result.read_text())["status"] == run["nodes"][task]["state"] == "succeeded"
    for task in ("evaluation/evaluate", "evaluation/rollout"):
        assert run["nodes"][task]["state"] == "skipped"
