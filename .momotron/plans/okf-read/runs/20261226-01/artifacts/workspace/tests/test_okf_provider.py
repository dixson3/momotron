import json
import shutil
from hashlib import sha256

import pytest

from skills.momotron.scripts.momotron_lib import okf

pytestmark = pytest.mark.req("REQ-MOMO-020")


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.chdir(tmp_path)
    shutil.copytree(okf.PACKAGE, tmp_path / "package")
    monkeypatch.setattr(okf, "PACKAGE", tmp_path / "package")
    return tmp_path


def install(home, capability):
    root = home / ".agents/skills" / f"okf-{capability}"
    for name, data in okf.resolve(capability).files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    return root


def test_inventory(home):
    rows = json.loads((okf.PACKAGE / "manifest.json").read_bytes())["files"]
    assert len(rows) == 10
    for _name, row in rows.items():
        assert sha256((okf.PACKAGE / row["path"]).read_bytes()).hexdigest() == row["sha256"]
    assert (
        rows["okf-consume/scripts/scan.py"]["sha256"]
        == "18b3d9914faa0248ad6d3dff255cd9c27959c819228ed099b5ffb41be7057e6d"
    )
    assert (
        rows["okf-generate/scripts/validate.py"]["sha256"]
        == "7f92df7d6a2118a5b7e5c388aa97de48f6ad31b942abc9e2fc7d344830661f49"
    )


@pytest.mark.parametrize("installed", [(), ("consume",), ("generate",), ("consume", "generate")])
def test_independent(home, installed):
    for capability in installed:
        root = install(home, capability)
        (root / "scripts/json.py").write_text("raise RuntimeError")
    for capability in ("consume", "generate"):
        provider = okf.resolve(capability)
        assert provider.source == ("user" if capability in installed else "packaged")
        assert "scripts/json.py" not in provider.files


@pytest.mark.parametrize("name", ["SKILL.md", "references/trust.md", "scripts/scan.py"])
def test_drift(home, name):
    path = install(home, "consume") / name
    original = path.read_bytes()
    path.write_bytes(original.replace(b"0.1.0", b"0.2.0") if name == "SKILL.md" else original + b" ")
    assert okf.resolve("consume").reason == "digest-mismatch"
    target = home / "original"
    target.write_bytes(original)
    path.unlink()
    path.symlink_to(target)
    assert okf.resolve("consume").reason == "symlink"
    (okf.PACKAGE / "okf-consume/guide.md").write_bytes(b"bad")
    with pytest.raises(ValueError, match="digest-mismatch"):
        okf.resolve("consume")
