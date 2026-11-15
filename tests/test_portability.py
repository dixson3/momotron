"""Relocation without original config, catalog or cache (REQ-MOMO-004.f)."""
import shutil

import pytest
from helpers import make_bundle, make_project, plan_doc, process_doc, write_json
from momotron_lib import bundle as bmod
from momotron_lib import config as cfgmod

pytestmark = pytest.mark.req("REQ-MOMO-004")


def test_relocated_bundle_keeps_semantics_without_sources(tmp_path, monkeypatch):
    dig = process_doc("dig")
    proj = make_project(tmp_path, monkeypatch, processes=[(dig, {"scripts/a.sh": "echo a\n"})])
    plan = plan_doc(steps=[{"id": "p", "title": "p", "type": "process", "process": "dig"}])
    b, cfg = make_bundle(proj, plan)
    bmod.freeze(b, cfg)
    appr = bmod.record_approval(b, "james", "ok", None)
    digest = b.definition_digest()

    moved = tmp_path / "other-machine" / "bundle"
    shutil.copytree(b.path, moved)
    shutil.rmtree(proj)  # original project config, project processes and cache are gone
    shutil.rmtree(tmp_path / "xdg", ignore_errors=True)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "empty-xdg"))

    m = bmod.Bundle(moved)
    assert m.validate()["valid"]
    assert m.definition_digest() == digest
    assert m.approval_state()["state"] == "current"
    assert m.approval_state()["approval"]["at"] == appr["at"]
    assert m.process("dig")["id"] == "dig"


def test_upstream_edits_do_not_change_frozen_plan(tmp_path, monkeypatch):
    dig = process_doc("dig")
    proj = make_project(tmp_path, monkeypatch, processes=[(dig, {})])
    plan = plan_doc(steps=[{"id": "p", "title": "p", "type": "process", "process": "dig"}])
    b, cfg = make_bundle(proj, plan)
    bmod.freeze(b, cfg)
    d0 = b.definition_digest()
    write_json(proj / ".momotron/config.json",
               {"review_process": "test-review", "processes": {"dig": process_doc("dig", title="changed")}})
    assert b.definition_digest() == d0 and b.process("dig")["title"] == "dig"
    bmod.freeze(b, cfgmod.resolve(proj))  # explicit re-freeze picks up the change
    assert b.definition_digest() != d0


def test_hash_tamper_after_relocation_detected(tmp_path, monkeypatch):
    dig = process_doc("dig")
    proj = make_project(tmp_path, monkeypatch, processes=[(dig, {})])
    plan = plan_doc(steps=[{"id": "p", "title": "p", "type": "process", "process": "dig"}])
    b, cfg = make_bundle(proj, plan)
    bmod.freeze(b, cfg)
    bmod.record_approval(b, "james", "ok", None)
    moved = tmp_path / "moved"
    shutil.copytree(b.path, moved)
    (moved / "processes/dig/process.yaml").write_text(
        (moved / "processes/dig/process.yaml").read_text().replace("title: dig", "title: evil"))
    m = bmod.Bundle(moved)
    assert not m.validate()["valid"]
    assert m.approval_state()["state"] == "stale"


def test_no_absolute_machine_paths_in_definition(tmp_path, monkeypatch):
    proj = make_project(tmp_path, monkeypatch)
    b, cfg = make_bundle(proj, plan_doc())
    bmod.freeze(b, cfg)
    for f in b.iter_definition_files():
        text = f.read_text(errors="ignore")
        assert str(tmp_path) not in text, f
