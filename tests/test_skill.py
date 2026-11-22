"""Skill guidance and documentation truth (REQ-MOMO-011)."""

import re
import shlex

import pytest
from conftest import ROOT, SKILL
from momotron_lib.cli import build_parser
from momotron_lib.yamlio import load_yaml_text

pytestmark = pytest.mark.req("REQ-MOMO-011")
DOCS = [SKILL / "SKILL.md", ROOT / "README.md"]


def frontmatter(path):
    text = path.read_text()
    assert text.startswith("---\n")
    return load_yaml_text(text.split("---\n", 2)[1], str(path))


def test_skill_frontmatter_is_discoverable():
    fm = frontmatter(SKILL / "SKILL.md")
    assert fm["name"] == "momotron" and len(fm["description"]) <= 1024
    assert "TRIGGER" in fm["description"]


def test_skill_covers_the_lifecycle_and_uses_only_its_own_runtime():
    text = (SKILL / "SKILL.md").read_text()
    for heading in (
        "Start",
        "Dispatch",
        "Human",
        "Review",
        "Approve",
        "Execute",
        "Resume",
        "Manual",
        "Customize",
    ):
        assert re.search(rf"^## .*{heading}", text, re.M), heading
    # thin: no hard-coded lifecycle sequence of planning node ids
    assert not re.search(r"planning/(scope|draft|investigate)/", text)
    assert "scripts/momotron.py" in text
    assert not re.search(r"\b(yf|bd|beads|yoshiko)\b", text, re.I)


def test_role_prompts_exist_and_are_referenced():
    text = (SKILL / "SKILL.md").read_text()
    for role in ("worker", "controller", "reviewer"):
        assert (SKILL / "agents" / f"{role}.md").is_file(), role
        assert f"agents/{role}.md" in text, role
    # lifecycle prompts live in the process bundles that own them, not at the skill root
    for rel in (
        "planning-scope/agents/scoper.md",
        "planning-investigate/agents/investigator.md",
        "planning-draft/agents/drafter.md",
        "planning-revision/agents/reviser.md",
        "planning-review/agents/red-team.md",
        "planning-review/agents/reviser.md",
    ):
        assert (SKILL / "processes" / rel).is_file(), rel
    for gone in ("drafter", "reviser", "conformance-reviewer", "red-team-reviewer"):
        assert not (SKILL / "agents" / f"{gone}.md").exists(), gone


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
    assert len(cmds) >= 20
    bad = []
    for doc, cmd in cmds:
        try:
            parser.parse_args(shlex.split(cmd))
        except SystemExit:
            bad.append(f"{doc}: momotron {cmd}")
    assert not bad, bad


def test_readme_documents_install_run_resume_customize_bind_limits():
    text = (ROOT / "README.md").read_text()
    for needle in (
        "npx skills add",
        "uvx --from",
        "## Running and resuming",
        "## Customizing processes",
        "## Target binding",
        "## Limitations",
        "`current`",
        "`command`",
        "`acpx`",
        "MIT",
    ):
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
