"""Skill guidance and documentation truth (REQ-MOMO-011)."""

import re
import shlex

import pytest
from conftest import ROOT, SKILL
from momotron_lib.cli import build_parser

pytestmark = pytest.mark.req("REQ-MOMO-011")
DOCS = [SKILL / "SKILL.md", ROOT / "README.md"]


def test_skill_frontmatter_is_discoverable():
    frontmatter = (SKILL / "SKILL.md").read_text().split("---\n", 2)[1]
    assert re.search(r"^name: momotron$", frontmatter, re.M)
    description = frontmatter.split("description:", 1)[1].strip()
    assert "TRIGGER" in description and len(description) <= 1024


def test_skill_covers_the_lifecycle_and_uses_only_its_own_runtime():
    text = (SKILL / "SKILL.md").read_text()
    for heading in ("Plan and review", "Execute and resume", "Render and review"):
        assert f"## {heading}" in text
    for verb in ("graph plan-submit", "graph answer", "graph dispatch", "graph rerun"):
        assert verb in text
    assert "convert" not in text and "--engine yaml" not in text
    # thin: no hard-coded lifecycle sequence of planning node ids
    assert not re.search(r"planning/(scope|draft|investigate)/", text)
    assert "scripts/momotron.py" in text
    assert not re.search(r"\b(yf|bd|beads|yoshiko)\b", text, re.I)


def test_graph_role_prompts_are_bundled():
    for process, role in (
        ("plan-task", "worker"),
        ("plan-controller", "controller"),
        ("plan-validation", "reviewer"),
    ):
        assert (SKILL / "graph" / "processes" / process / "agents" / f"{role}.md").is_file(), role


def _doc_commands():
    out = []
    for doc in DOCS:
        text = doc.read_text()
        cands = re.findall(r"`\$MOMO ([^`]+)`", text)
        for block in re.findall(r"```bash\n(.*?)```", text, re.S):
            for line in block.splitlines():
                for part in line.split("#")[0].split("&&"):
                    m = re.match(r"^(?:\$MOMO|momotron)\s+(.*)$", part.strip())
                    if m:
                        cands.append(m.group(1))
        for c in cands:
            c = c.replace("…", "x").replace("|current|command|acpx]", "]")
            c = re.sub(r"\[[^\]]*\]", "", c)  # optional parts
            c = re.sub(r"<[^>]+>", "x", c)
            c = c.replace("retry|fail|accept-with-evidence", "retry")
            c = c.replace("$EDITOR", "x").replace("$PWD", "/tmp")
            out.append((doc.name, c.strip()))
    return out


def test_every_documented_command_parses():
    parser = build_parser()
    cmds = _doc_commands()
    assert len(cmds) >= 12
    bad = []
    for doc, cmd in cmds:
        try:
            parser.parse_args(shlex.split(cmd))
        except SystemExit:
            bad.append(f"{doc}: momotron {cmd}")
    assert not bad, bad


def test_readme_documents_graph_install_and_lifecycle():
    text = (ROOT / "README.md").read_text()
    for needle in ("skills add", "uv tool install", "momotron plan start", "momotron feedback import"):
        assert needle in text, needle


def test_markdown_tables_have_consistent_columns():
    for doc in [*DOCS, *sorted((ROOT / "docs").rglob("*.md"))]:
        groups, cur = [], []
        for ln in doc.read_text().splitlines():
            if ln.startswith("|"):
                cur.append(ln)
            elif cur:
                groups.append(cur)
                cur = []
        if cur:
            groups.append(cur)
        for g in groups:
            widths = {len(re.sub(r"`[^`]*`", "``", r).strip().strip("|").split("|")) for r in g}
            assert len(widths) == 1, (doc.name, g[0], widths)
