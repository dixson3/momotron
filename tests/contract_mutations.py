"""Disposable controls for the offline repository check. Run explicitly."""

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from checks import contracts as gate  # noqa: E402

pytestmark = pytest.mark.req("REQ-MOMO-001")


@pytest.fixture
def copy(tmp_path):
    scratch = tmp_path / "candidate"
    for name in ("docs/adr", "docs/specs", "skills/momotron/tools/scripts", "skills/momotron/scripts"):
        shutil.copytree(ROOT / name, scratch / name, ignore=shutil.ignore_patterns("__pycache__"))
    for page in (ROOT / "docs").glob("*.md"):
        shutil.copy(page, scratch / "docs")
    shutil.copytree(ROOT / "docs/validation", scratch / "docs/validation")
    return scratch


def test_sparse_and_missing_inventory(copy):
    folder = copy / "docs/adr"
    for file in folder.glob("[0-9]*.md"):
        if file.name[:4] not in ("0001", "0022"):
            file.unlink()
    index = folder / "README.md"
    index.write_text(
        "\n".join(line for line in index.read_text().splitlines() if "(0001-" in line or "(0022-" in line)
        + "\n"
    )
    assert gate.decisions(copy) == 2
    for file in folder.glob("[0-9]*.md"):
        file.unlink()
    index.write_text("# Empty\n")
    with pytest.raises(ValueError, match="empty ADR inventory"):
        gate.decisions(copy)


@pytest.mark.parametrize(
    ("kind", "message"),
    [
        ("orphan", "orphan"),
        ("number", "duplicate ADR"),
        ("status", "invalid status"),
        ("replacement", "missing reciprocal"),
        ("contradiction", "status conflicts"),
        ("amendment", "missing Amended by"),
        ("title", "mismatched title"),
    ],
)
def test_bad_record(copy, kind, message):
    folder = copy / "docs/adr"
    one = next(folder.glob("0001-*"))
    two = next(folder.glob("0002-*"))
    index = folder / "README.md"
    if kind == "orphan":
        index.write_text(index.read_text().replace(one.name, "absent.md"))
    if kind == "number":
        shutil.copy(one, folder / "0001-zzzz.md")
    if kind == "status":
        one.write_text(one.read_text().replace("Accepted and implemented", "Typo"))
    if kind == "title":
        one.write_text(one.read_text().replace("# 0001", "# 0003"))
    if kind == "amendment":
        one.write_text(one.read_text().replace("Accepted and implemented", "Amended"))
    if kind == "contradiction":
        one.write_text(one.read_text() + f"\nSupersedes: [ADR-002]({two.name})\n")
        two.write_text(two.read_text() + f"\nSuperseded by: [ADR-001]({one.name})\n")
    if kind == "replacement":
        one.write_text(one.read_text() + f"\nSupersedes: [ADR-002]({two.name})\n")
    with pytest.raises(ValueError, match=message):
        gate.decisions(copy)


def test_stale_examples_and_fragments(copy):
    page = copy / "README.md"
    page.write_text("[old](docs/specs/README.md#unknown)\n")
    with pytest.raises(ValueError, match="broken fragment"):
        gate.fragments(copy)
    page.write_text("`momotron graph inspect-outdated --wrong`\n")
    with pytest.raises(ValueError, match="stale example"):
        gate.examples(copy)


@pytest.mark.parametrize("name", ["README.md", "CONTRIBUTING.md"])
def test_ordinary_guide_links(copy, name):
    (copy / "README.md").write_text("# Home\n")
    (copy / name).write_text("[guide](docs/missing.md)\n")
    with pytest.raises(ValueError, match="broken link"):
        gate.fragments(copy)


def test_flags_after_values(copy):
    page = copy / "README.md"
    for command in ("service inspect id", 'service register PLAN --workspace "path with spaces"'):
        page.write_text(f"momotron {command} --missing-option-104\n")
        with pytest.raises(ValueError, match="stale example .*--missing-option-104"):
            gate.examples(copy)
    page.write_text("momotron service inspect -- --literal-id\n")
    gate.examples(copy)


def test_reader_and_diagram(copy):
    reviewed = json.loads((ROOT / gate.REVIEW).read_bytes())
    for file in (ROOT / "docs").glob("how-momotron-works.*"):
        shutil.copy(file, copy / "docs")
    shutil.copytree(ROOT / "docs/diagrams", copy / "docs/diagrams")
    gate.reader(copy, reviewed)
    source = copy / "docs/how-momotron-works.md"
    original = source.read_bytes()
    source.write_bytes(original + b"\nA new instruction.\n")
    with pytest.raises(ValueError, match="embedded Markdown"):
        gate.reader(copy, reviewed)
    source.write_bytes(original)
    diagram = copy / "docs" / next(iter(reviewed["figures"]))
    diagram.write_text(diagram.read_text() + "\n  Note over C: New input\n")
    with pytest.raises(ValueError, match="re-render"):
        gate.reader(copy, reviewed)


def test_public_option_without_contract(copy):
    shutil.copytree(ROOT / "tests", copy / "tests", ignore=shutil.ignore_patterns("__pycache__"))
    for item in ("requirements-matrix.md", "architecture.md"):
        shutil.copy(ROOT / "docs" / item, copy / "docs")
    parser = copy / "skills/momotron/scripts/momotron_lib/cli.py"
    old = gate.inventory(copy / "skills/momotron/scripts")
    parser.write_text(
        parser.read_text().replace(
            "    return parser\n",
            '    parser.add_argument("--contract-proof",action="store_true")\n    return parser\n',
            1,
        )
    )
    help_text = subprocess.check_output(
        [sys.executable, "-IB", str(copy / "skills/momotron/scripts/momotron.py"), "--help"],
        cwd=copy,
        text=True,
    )
    assert "--contract-proof" in help_text
    new = gate.inventory(copy / "skills/momotron/scripts")
    assert set(new) - set(old) == {"momotron --contract-proof"}
    subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "--noconftest", "tests/test_coverage.py"], cwd=copy, check=True
    )
    reviewed = json.loads((ROOT / gate.REVIEW).read_bytes())
    changes = {"momotron --contract-proof": new["momotron --contract-proof"]}
    with pytest.raises(
        ValueError, match="missing SPEC, requirement and public test for momotron --contract-proof"
    ):
        gate.review_impact(copy, reviewed, changes, reviewed["digest"])
    parser.write_text((ROOT / parser.relative_to(copy)).read_text())
    assert gate.inventory(copy / "skills/momotron/scripts") == old
    gate.review_impact(copy, reviewed, {}, reviewed["digest"])


def test_requirement_and_no_change(copy):
    review = json.loads((ROOT / gate.REVIEW).read_bytes())
    (copy / "README.md").write_text("# Momotron\n")
    review.pop("areas")
    review["harmless"] = "Only spelling changed in README.md. Heading and links still resolve."
    gate.review_impact(copy, review, {}, review["digest"], {"README.md"})
    with pytest.raises(ValueError, match="stale review"):
        gate.review_impact(copy, review, {}, "different")
    review["harmless"] = "fine"
    with pytest.raises(ValueError, match="unsupported no-change"):
        gate.review_impact(copy, review, {}, review["digest"], {"README.md"})
    shutil.copy(ROOT / "docs/requirements-matrix.md", copy / "docs")
    review["surface"] = {"momotron extra": ["SPEC-001", "REQ-MOMO-999", "test_cli.py"]}
    with pytest.raises(ValueError, match="unresolved mapping"):
        gate.review_impact(copy, review, {"momotron extra": None}, "different")


def test_policy_needs_activation(copy):
    (copy / "checks").mkdir()
    (copy / ".momotron").mkdir()
    shutil.copy(ROOT / gate.FIXTURE, copy / gate.FIXTURE)
    (copy / gate.POLICY).write_text("{}")
    with pytest.raises(ValueError, match="active .* differs"):
        gate.policy(copy, None)
    shutil.copy(copy / gate.FIXTURE, copy / gate.POLICY)
    assert gate.policy(copy, None) == gate.policy(copy, gate.FIXTURE)


def test_modified_candidate_invalidates_review(copy, monkeypatch):
    note = copy / "README.md"
    note.write_text("# Operators\n")
    monkeypatch.setattr(gate, "git", lambda *args: b"README.md\0")
    claim = json.loads((ROOT / gate.REVIEW).read_text())
    claim["harmless"] = "Only the spelling of README.md changed and anchor lookup still succeeds."
    claim["digest"] = gate.candidate_digest(copy, "reviewed-base", "approved-policy")
    gate.review_impact(copy, claim, {}, claim["digest"], {"README.md"})
    for extra in ("checks/contracts.py", "docs/guide.md"):
        with pytest.raises(ValueError, match="unsupported no-change"):
            gate.review_impact(copy, claim, {}, claim["digest"], {"README.md", extra})
    note.write_text("# Changed instructions\n")
    with pytest.raises(ValueError, match="stale review"):
        gate.review_impact(copy, claim, {}, gate.candidate_digest(copy, "reviewed-base", "approved-policy"))


def test_project_settings_invalidate_review(copy, monkeypatch):
    settings = copy / ".momotron/config.json"
    settings.parent.mkdir()
    settings.write_text("{}")
    monkeypatch.setattr(gate, "git", lambda *args: b".momotron/config.json\0")
    original = gate.candidate_digest(copy, "base", "policy")
    settings.write_text('{"plans_root": "docs/plans"}')
    assert gate.candidate_digest(copy, "base", "policy") != original
    assert gate.checked_paths(copy, "base") == {".momotron/config.json"}


def test_overview_keeps_legacy_heading(copy, monkeypatch):
    shutil.rmtree(copy / "docs")
    (copy / "docs").mkdir()
    origin = "# History\n## ADR-001 · Legacy\n### Original fragment\n"
    monkeypatch.setattr(gate, "git", lambda *args: origin.encode())
    (copy / "README.md").write_text("# Project\n")
    (copy / "CONTRIBUTING.md").write_text("# Notes\n")
    (copy / "docs/architecture.md").write_text("## ADR-001 · Legacy\n")
    with pytest.raises(ValueError, match="missing legacy heading Original fragment"):
        gate.fragments(copy)


def test_mapping_requires_the_identified_spec(copy):
    shutil.copy(ROOT / "docs/requirements-matrix.md", copy / "docs")
    proof = json.loads((ROOT / gate.REVIEW).read_bytes())
    key = "momotron --contract-proof"
    proof["surface"] = {key: ["SPEC-001", "REQ-MOMO-002", "test_cli.py"]}
    folder = copy / "docs/specs"
    with (folder / "README.md").open("a") as index:
        index.write(f"\n{key} REQ-MOMO-002\n")
    with pytest.raises(ValueError, match="missing specification text in .*execution.md"):
        gate.review_impact(copy, proof, {key: None}, proof["digest"])
    with (folder / "execution.md").open("a") as spec:
        spec.write(f"\n{key} prints the reviewed contract version for REQ-MOMO-002.\n")
    gate.review_impact(copy, proof, {key: None}, proof["digest"])
