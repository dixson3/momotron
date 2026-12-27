import json
import shutil
from hashlib import sha256

import pytest

from skills.momotron.scripts.momotron_lib import graph_record, graph_tools, okf, okf_pins
from skills.momotron.scripts.momotron_lib.errors import MomoError

pytestmark = pytest.mark.req("REQ-MOMO-020")


def seal(run, tools):
    raw = json.dumps({"bundled_tools": tools}).encode()
    (run / "inputs/manifest.json").write_bytes(raw)
    (run / "run.json").write_text(json.dumps({"inputs_manifest_sha256": sha256(raw).hexdigest()}))


@pytest.fixture
def pinned(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    skill = tmp_path / ".agents/skills/okf-consume"
    for key, data in okf.resolve("consume").files.items():
        path = skill / key
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    tools = graph_tools.pin_tools(tmp_path / "inputs")
    seal(tmp_path, tools)
    shutil.rmtree(skill)
    return tmp_path


def test_selection_and_members(pinned):
    assert okf_pins.provider(pinned, "consume").source == "user"
    assert okf_pins.provider(pinned, "generate").source == "packaged"
    root = pinned / "inputs/okf"
    expected = {str(path.relative_to(pinned)) for path in root.rglob("*") if path.is_file()}
    (root / "stray").touch()
    assert {p for p in graph_record.pinned_inputs(pinned) if p.startswith("inputs/okf/")} == expected


@pytest.mark.parametrize("mode", ["missing", "changed", "symlink", "manifest", "escape"])
def test_tamper(pinned, mode):
    path = pinned / "inputs/okf/adapter/okf_adapter.py.lock"
    if mode == "missing":
        path.unlink()
    elif mode == "symlink":
        path.rename(pinned / "copy")
        path.symlink_to(pinned / "copy")
    elif mode == "manifest":
        (pinned / "inputs/manifest.json").write_text("{}")
    elif mode == "escape":
        tools = json.loads((pinned / "inputs/manifest.json").read_bytes())["bundled_tools"]
        tools["okf"]["files"]["../run.json"] = "bad"
        seal(pinned, tools)
    else:
        path.write_bytes(b"changed")
    with pytest.raises(MomoError, match="sealed"):
        graph_record.pinned_inputs(pinned)


def test_legacy(pinned):
    seal(pinned, {"tools": {}})
    shutil.rmtree(pinned / "inputs/okf")
    assert not okf_pins.verify(pinned)
    assert graph_record.pinned_inputs(pinned) == {"inputs/manifest.json", "inputs/tools/registry.json"}
    with pytest.raises(MomoError, match="new run"):
        okf_pins.provider(pinned, "consume")
