"""Coverage gate: every SPEC requirement has at least one marked test (REQ-MOMO-001.c)."""
import ast
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


def spec_requirements() -> set[str]:
    text = (ROOT / "SPEC.md").read_text()
    return set(re.findall(r"^## (REQ-MOMO-\d{3})\b", text, re.M))


def marked_requirements() -> set[str]:
    found = set()
    for path in (ROOT / "tests").glob("test_*.py"):
        for node in ast.walk(ast.parse(path.read_text())):
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                    and node.func.attr == "req" and node.args
                    and isinstance(node.args[0], ast.Constant)):
                found.add(node.args[0].value)
    return found


@pytest.mark.req("REQ-MOMO-001")
def test_spec_declares_nineteen_requirements():
    assert spec_requirements() == {f"REQ-MOMO-{n:03d}" for n in range(1, 20)}


@pytest.mark.req("REQ-MOMO-001")
def test_every_requirement_has_a_test():
    missing = spec_requirements() - marked_requirements()
    assert not missing, f"requirements without tests: {sorted(missing)}"


@pytest.mark.req("REQ-MOMO-001")
def test_markers_name_known_requirements():
    unknown = marked_requirements() - spec_requirements()
    assert not unknown, f"markers naming unknown requirements: {sorted(unknown)}"


@pytest.mark.req("REQ-MOMO-001")
def test_contract_documents_exist_and_name_all_requirements():
    for doc in ("docs/architecture.md", "docs/okf-profile.md", "docs/requirements-matrix.md",
                "docs/validation/target-binding.md"):
        assert (ROOT / doc).is_file(), doc
    matrix = (ROOT / "docs/requirements-matrix.md").read_text()
    for req in spec_requirements():
        assert req in matrix
    binding = (ROOT / "docs/validation/target-binding.md").read_text()
    assert "dixson3/momotron" in binding and "unborn" in binding
