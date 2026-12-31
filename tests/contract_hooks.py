"""Explicit, offline PIM proof for the active repository policy."""

import hashlib
import json
import os
import re
import shutil
import sys
from pathlib import Path
from urllib.parse import unquote

import pytest

ROOT = Path(__file__).resolve().parents[1]
SKILL = Path(os.environ.get("PROOF_SKILL", ROOT / "skills/momotron")).resolve()
sys.path.insert(0, str(SKILL / "scripts"))

from momotron_lib import skill_root  # noqa: E402
from test_graph_policy import (  # noqa: E402
    AGENTS,
    MomoError,
    X,
    compare,
    drive,
    plan_text,
    setup,  # noqa: F401
)

pytestmark = [pytest.mark.pim, pytest.mark.req("REQ-MOMO-029")]


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_contract_hooks(setup, tmp_path, monkeypatch):  # noqa: F811
    assert skill_root().resolve() == SKILL
    assert X.__file__ and Path(X.__file__).resolve().is_relative_to(SKILL)
    print("source", SKILL, "tool registry", digest(SKILL / "tools/registry.json"))
    candidate = ROOT / ".momotron/policy.json"
    assert candidate.read_bytes() == (ROOT / "checks/policy.candidate.json").read_bytes()
    pl, policy = setup(plan_text(), json.loads(candidate.read_bytes()))
    workspace = tmp_path / "hook checkout"
    shutil.copytree(ROOT / "docs", workspace / "docs")
    for page in (ROOT / "docs").rglob("*.md"):
        for link in re.findall(r"\]\(([^)\s]+)", page.read_text()):
            if ":" in link or not link.startswith(".."):
                continue
            source = (page.parent / unquote(link.split("#")[0])).resolve()
            assert source.is_relative_to(ROOT)
            target = workspace / source.relative_to(ROOT)
            if source.is_dir():
                target.mkdir(parents=True, exist_ok=True)
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(source, target)
    (workspace / ".momotron").mkdir(exist_ok=True)
    shutil.copyfile(candidate, workspace / ".momotron/policy.json")
    assert drive(pl, AGENTS)["state"] == "validated"
    assert policy.resolve()["interventions"] == []
    sealed = policy.seal()["sealed"]
    hooks = {"adr-sync": "docs/adr/README.md", "docs-sync": "docs/specs/README.md"}
    assert {(s["owner"], s["hook"]) for s in sealed} == {(e, h) for e in ("e1", "e2", "e3") for h in hooks}

    def assess(packet):
        reply = compare({})(packet)
        guide = hooks[packet["hook"]]
        reply["outputs"]["evidence"] = [
            f"{guide} {digest(workspace / guide)} matches the linked checkout contract in docs/specs/checkout.md. "
            "The second epic changes only the local qualification procedure. Its launch and refusal rules stay current."
        ]
        return reply

    for child in ("t1", "t2", "t3"):
        policy.close(child)
    with pytest.raises(MomoError, match="guard"):
        policy.close("e1")
    replayed = []
    original = X.Driver._run_tool

    def lose_ack(driver, dispatcher, step, attempt):
        original(driver, dispatcher, step, attempt)
        if not step.element.endswith("/update"):
            return
        index = workspace / hooks[current]
        before = index.read_bytes(), index.stat().st_mtime_ns
        again = dispatcher.execute(step, attempt)
        assert again.evidence["tool"]["status"] == "already-applied"
        assert X.submit(
            driver.pl,
            step.pr,
            step.occurrence,
            attempt,
            again,
            dispatcher.claimant,
            driver.owner,
            step.element,
        )["replayed"]
        assert before == (index.read_bytes(), index.stat().st_mtime_ns)
        replayed.append(current)

    monkeypatch.setattr(X.Driver, "_run_tool", lose_ack)
    for current, filename in hooks.items():
        index = workspace / filename
        author = index.read_bytes()
        key = current + "-audit"
        text = (
            "[checkout](checkout.md)"
            if current == "docs-sync"
            else "[0021](" + next(index.parent.glob("0021-*.md")).name + ")"
        )
        result = policy.run_hook("e1", current, workspace, compare({(current, "e1"): (key, text)}))
        assert result["outcome"] == "succeeded", result
        evidence = result["evidence"]
        assert evidence["route"] == "update" and evidence["affected"][filename] == digest(index)
        assert evidence["tools"]["verify" if current == "adr-sync" else "check"]["outputs"]["ok"]
        assert index.read_bytes().startswith(author) and index.read_text().count(f"- {key}: ") == 1
        before = digest(index)
        result = policy.run_hook("e2", current, workspace, assess)
        assert result["outcome"] == "succeeded", result
        assert result["evidence"]["route"] == "no-change"
        assert result["evidence"]["evidence"][0].startswith(f"{filename} {before} matches")
        assert result["evidence"]["tools"]["verify" if current == "adr-sync" else "check"]["outputs"]["ok"]
        assert digest(index) == before
        print(SKILL, current, result["definition_sha256"], hashlib.sha256(author).hexdigest(), before)
    # Additional audit links must remain compatible with the release gate.
    import test_coverage

    with monkeypatch.context() as coverage:
        coverage.setattr(test_coverage, "DOCS", workspace / "docs")
        test_coverage.test_adr_requirements_match_test_coverage_and_matrix()
    assert sorted(replayed) == sorted(hooks)
    for epic in ("e1", "e2"):
        assert policy.close(epic)["closed"]
    for hook, name in hooks.items():
        path = workspace / name
        path.write_text(path.read_text() + "\n[bad](9999-absent.md)\n")
        failed = policy.run_hook("e3", hook, workspace, assess)
        assert failed["outcome"] == "exhausted"
        with pytest.raises(MomoError) as refused:
            policy.close("e3")
        assert refused.value.code == "close-guarded"
        path.write_bytes((ROOT / name).read_bytes())
        assert policy.run_hook("e3", hook, workspace, assess)["outcome"] == "succeeded"
    assert policy.close("e3")["closed"]
