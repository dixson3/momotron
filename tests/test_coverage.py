"""Check the ADR requirement IDs against test markers and the published matrix."""

import ast
import re
from collections import defaultdict
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
REQ = r"REQ-MOMO-\d{3}"
pytestmark = pytest.mark.req("REQ-MOMO-001")


def test_adr_requirements_match_test_coverage_and_matrix():
    architecture = (ROOT / "docs/architecture.md").read_text()
    requirements = {
        req
        for line in architecture.splitlines()
        if line.startswith("Requirements: ")
        for req in re.findall(REQ, line)
    }
    modules = defaultdict(set)
    for path in (ROOT / "tests").glob("test_*.py"):
        for node in ast.walk(ast.parse(path.read_text())):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "req"
                and node.args
                and isinstance(node.args[0], ast.Constant)
            ):
                modules[node.args[0].value].add(path.name)

    matrix = (ROOT / "docs/requirements-matrix.md").read_text()
    rows = {
        req: set(re.findall(r"`(test_\w+\.py)`", cells))
        for req, cells in re.findall(rf"^\| ({REQ}) \| (.+) \|$", matrix, re.M)
    }
    assert requirements == modules.keys()
    assert rows == dict(modules)
