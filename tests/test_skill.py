"""Skill guidance and documentation truth (REQ-MOMO-011)."""

import json
import re
import shlex
import shutil
import subprocess
from pathlib import Path
from string import Template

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
                        cands.append(m.group(1).removesuffix(" || code=$?"))
        for c in cands:
            c = c.replace("…", "x").replace("|current|command|acpx]", "]")
            c = re.sub(r"\[[^\]]*\]", "", c)  # optional parts
            c = re.sub(r"<[^>]+>", "x", c)
            c = c.replace("retry|fail|accept-with-evidence", "retry")
            c = c.replace("$EDITOR", "x").replace("$PWD", "/tmp").replace("$GENERATION", "1")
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


@pytest.mark.parametrize("skill", ["momotron", "momorun"])
def test_standalone_links(tmp_path, skill):
    bundle = shutil.copytree(ROOT / "skills" / skill, tmp_path / "installed")
    docs = [bundle / "SKILL.md"]
    if skill == "momotron":
        docs.append(bundle / "examples/README.md")
    for doc in docs:
        for link in re.findall(r"\]\(([^)]+)\)", doc.read_text()):
            if link.startswith("https://example.org/"):
                continue
            path, _, fragment = link.partition("#")
            if path.startswith("https://github.com/"):
                assert path.startswith("https://github.com/dixson3/momotron/blob/"), link
                revision, target = path.split("/blob/")[1].split("/", 1)
                assert re.fullmatch("[a-f0-9]{40}", revision)
                content = subprocess.check_output(
                    ["git", "show", f"{revision}:{target}"], cwd=ROOT, text=True
                )
            else:
                target = (doc.parent / path).resolve() if path else doc
                assert target.is_relative_to(bundle) and target.is_file(), link
                content = target.read_text()
            if fragment:
                headings = re.findall(r"^#+ (.+)$", content, re.M)
                assert fragment in [
                    re.sub("[^a-z0-9 -]", "", h.lower()).replace(" ", "-") for h in headings
                ], link


def test_readme_planning_loop(tmp_path, pim_binding):
    from test_graph_layout import cli
    from test_graph_planning import AGENTS

    section = (
        (ROOT / "README.md")
        .read_text()
        .split("## Quick start\n", 1)[1]
        .split("### Choose a plan collection")[0]
    )
    blocks = re.findall(r"\x60{3}bash\n(.*?)\x60{3}", section, re.S)
    commands = [
        line for block in blocks for line in block.splitlines() if line.startswith(("momotron ", '"$EDITOR"'))
    ]
    binding, init, new, edit, start, submit, advance, reedit, revise, again, launch = commands
    assert edit == reedit == '"$EDITOR" "$PLAN_FILE"'
    assert again == advance and launch.startswith('momotron run "$PLAN"')
    for cmd in (start, advance, again):
        assert cmd.endswith(" || code=$?")
    assert "--actor alice" in start
    for cmd in (submit, advance, revise):
        assert '--run "$RUN"' in cmd
    assert "packet_path" in section.split(start)[1].split(submit)[0]
    assert "state: validated" in section.split(launch)[0].split(revise)[1]
    site = Path(pim_binding.__file__).resolve().parents[1]
    values = {}

    def invoke(line, expected=0):
        args = shlex.split(Template(line.removesuffix(" || code=$?")).substitute(values))
        assert args[0] == "momotron"
        code, out = cli(tmp_path, site, *args[1:])
        assert code == expected, out
        return out

    report = invoke(binding)
    assert report["supported"] and report["stores"]["edn"]
    invoke(init)
    created = invoke(new)
    source = Path(created["plan_file"])
    values.update(PLAN=created["plan"], PLAN_FILE=str(source))
    source.write_text(source.read_text().replace("Record the design", "Document the API"))
    first = invoke(start, 10)
    values["RUN"] = first["run_id"]
    assert first["started"] == values["RUN"] and first["attempt"]
    assert invoke(advance, 10)["attempt"] == first["attempt"]
    current = first
    revision = None
    seen = set()
    for cycle in range(2):
        for role in ("validation:review", "validation:red-team"):
            assert current["kind"] == role
            assert current["attempt"] not in seen
            seen.add(current["attempt"])
            packet = json.loads(Path(current["packet_path"]).read_text())
            assert "Document the API" in packet["subject"]["plan"]
            assert packet["subject"]["plan"] == source.read_text()
            response = AGENTS[role](packet)
            if cycle == 0 and role == "validation:review":
                response["outputs"] = {
                    "verdict": "revise",
                    "findings": [
                        {
                            "subject": "design",
                            "severity": "blocking",
                            "text": "Name the API in the criterion",
                            "disposition": "open",
                        }
                    ],
                }
            values["ATTEMPT"] = current["attempt"]
            (tmp_path / "reply.json").write_text(json.dumps(response))
            assert invoke(submit)["outcome"] == "complete"
            current = invoke(advance, 0 if cycle and role == "validation:red-team" else 10)
        if cycle == 0:
            assert current["kind"] == "revision"
            source.write_text(source.read_text().replace("The design names", "The API design names"))
            (tmp_path / "dispositions.json").write_text(
                json.dumps({f["id"]: "fixed" for f in current["findings"]})
            )
            revision = invoke(revise)["revision"]
            assert revision["parent"] == current["subject"]
            current = invoke(again, 10)
    assert revision is not None
    assert current["result"] == "completed"
    assert current["state"] == "validated" and current["subject"] == revision["digest"]
