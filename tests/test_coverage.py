"""Keep decision, contract, matrix and pytest evidence in sync."""

import ast
import re
from collections import defaultdict
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
DOCS = ROOT / "docs"
REQ = r"REQ-MOMO-\d{3}"
pytestmark = pytest.mark.req("REQ-MOMO-001")


def requirements(path):
    lines = re.findall(r"^Requirements: (.+)$", path.read_text(), re.M)
    assert len(lines) == 1, path
    ids = lines[0].split(", ")
    assert all(re.fullmatch(REQ, item) for item in ids), path
    assert len(ids) == len(set(ids)), path
    return ids


def check_record_links(path):
    for url in re.findall(r"\]\(([^)]+)\)", path.read_text()):
        if "://" in url:
            continue
        filename, _, anchor = url.partition("#")
        target = path.parent / filename if filename else path
        assert target.is_file(), (path, url)
        if anchor:
            text = target.read_text()
            headings = re.findall(r"^#+ (.+)$", text, re.M)
            fragments = {re.sub(r"[^\w -]", "", h.lower()).replace(" ", "-") for h in headings}
            assert anchor in fragments or f'id="{anchor}"' in text, (path, url)


def record_references():
    decisions = defaultdict(set)
    specs = {}
    for directory, prefix, width in [("adr", "ADR", 4), ("specs", "SPEC", 3)]:
        folder = DOCS / directory
        index = (folder / "README.md").read_text()
        seen = set()
        for path in folder.glob("*.md"):
            if path.name == "README.md":
                continue
            check_record_links(path)
            heading = path.read_text().splitlines()[0]
            if directory == "adr":
                number = path.name.split("-")[0]
                assert heading.startswith(f"# {number} "), path
            else:
                assert re.match(r"^# SPEC-\d{3} ", heading), path
                number = heading.split()[1][-3:]
            assert number.isdigit() and len(number) == width, path
            assert number not in seen, path
            label = re.sub(r"^# \d+ [—-] ", "", heading) if directory == "adr" else heading.removeprefix("# ")
            assert index.count(f"[{label}]({path.name})") == 1, path
            seen.add(number)
            ref = f"{prefix}-{int(number):03}"
            assert ref in path.read_text() and ref in index
            link = f"[{ref}]({directory}/{path.name})"
            for req in requirements(path):
                if directory == "adr":
                    decisions[req].add(link)
                else:
                    assert req not in specs, req
                    specs[req] = link
        check_record_links(folder / "README.md")
        assert seen >= {f"{n:0{width}}" for n in range(1, 23 if directory == "adr" else 7)}
    return decisions, specs


def marked_modules():
    modules = defaultdict(set)
    for path in (ROOT / "tests").glob("test_*.py"):
        marked = False
        tree = ast.parse(path.read_text())
        assignments = [
            node
            for node in tree.body
            if isinstance(node, ast.Assign)
            and any(isinstance(target, ast.Name) and target.id == "pytestmark" for target in node.targets)
        ]
        assert len(assignments) <= 1, f"{path}: combine module marks in one pytestmark list"
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "req"
            ):
                assert len(node.args) == 1 and isinstance(node.args[0], ast.Constant), path
                req = node.args[0].value
                assert isinstance(req, str) and re.fullmatch(REQ, req), path
                modules[req].add(path.name)
                marked = True
        assert marked, path

    return modules


def test_adr_requirements_match_test_coverage_and_matrix():
    decisions, specs = record_references()
    modules = marked_modules()
    check_record_links(DOCS / "architecture.md")
    check_record_links(DOCS / "requirements-matrix.md")
    rows = {}
    matrix = (DOCS / "requirements-matrix.md").read_text()
    for line in matrix.splitlines():
        if not line.startswith("| REQ-"):
            continue
        req, contract, records, spec, tests = line.strip("|").strip().split(" | ")
        assert req not in rows and f'id="{req.lower()}"' in contract, req
        assert records.split(", ") == sorted(decisions[req]), req
        assert spec == specs[req], req
        names = tests.split(", ")
        assert len(names) == len(set(names)), req
        assert all(re.fullmatch(r"`test_\w+\.py`", name) for name in names), req
        rows[req] = {name.strip("`") for name in names}
    assert set(decisions) == set(specs) == set(modules) >= {f"REQ-MOMO-{i:03}" for i in range(1, 32)}
    assert rows == dict(modules)
