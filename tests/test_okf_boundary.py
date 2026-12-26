import os
from hashlib import sha256

import pytest

from skills.momotron.scripts.momotron_lib.okf_boundary import snapshot

pytestmark = pytest.mark.req("REQ-MOMO-020")


@pytest.fixture
def bundle(tmp_path):
    root = tmp_path / ".okf"
    (root / "sub").mkdir(parents=True)
    (root / "index.md").write_bytes(b"abc\r\n")
    (root / "a b").write_bytes(b"asset")
    (root / ".momotron").mkdir()
    (root / ".momotron/secret").write_bytes(b"hidden")
    return root


def capture(root, **limits):
    with snapshot(root.parent, root.name, **limits) as tree:
        return tree


def test_membership(bundle):
    tree = capture(bundle)
    assert not tree.root.exists()
    assert [m.name for m in tree.members] == ["a b", "index.md", "sub"]
    assert tree.members[1].size == 5
    assert tree.members[1].sha256 == sha256(b"abc\r\n").hexdigest()
    bundle = bundle.rename(bundle.parent / "other")
    assert capture(bundle).digest == tree.digest
    (bundle / "sub").rmdir()
    removed = capture(bundle).digest
    (bundle / "extra").touch()
    added = capture(bundle).digest
    (bundle / "extra").write_bytes(b"new")
    assert len({tree.digest, removed, added, capture(bundle).digest}) == 4


def test_paths(bundle):
    tree = capture(bundle)
    for value in ["../a%20b#x", "/a%20b", "%2e%2e%2fa%20b"]:
        assert tree.target("sub/page.md", value) == ("found", "a b")
    for value in ["../../file", "/%2e%2e/file", "https://example.org", "//host/file"]:
        assert tree.target("sub/page.md", value)[0] == "external"
    assert tree.target("index.md", "#section") == ("found", "index.md")
    assert tree.target("index.md", "/sub/")[0] == "found"
    assert tree.target("sub/page.md", "index.md")[0] == "gap"
    assert tree.target("sub/page.md", "index.md", legacy_field=True)[0] == "found"
    assert tree.target("index.md", "all data", resource=True)[0] == "scope"


@pytest.mark.parametrize("raw", ["", ".", "..", "/tmp", "../x", "a/../b", ".momotron", "a/.momotron/b"])
def test_invalid_root(tmp_path, raw):
    with pytest.raises(ValueError, match="invalid-root"), snapshot(tmp_path, raw):
        pytest.fail()


@pytest.mark.parametrize("name", ["root", "ancestor", "index.md", "sub/link", "asset", "fifo", "swap"])
def test_no_outside_read(bundle, name, monkeypatch):
    outside = bundle.parent / "outside"
    outside.write_bytes(b"secret")
    identity = outside.stat()
    read = os.read
    opened = os.open
    raw = ".okf"
    reads = []

    def guarded(fd, size):
        reads.append(os.path.samestat(os.fstat(fd), identity))
        return read(fd, size)

    def swap(path, flags, *args, **kwargs):
        if path == "index.md":
            (bundle / path).unlink()
            (bundle / path).symlink_to(outside)
        return opened(path, flags, *args, **kwargs)

    monkeypatch.setattr(os, "read", guarded)
    if name in ("root", "ancestor"):
        (bundle.parent / "alias").symlink_to(bundle)
        raw = "alias" if name == "root" else "alias/sub"
    elif name == "fifo":
        os.mkfifo(bundle / name)
    elif name == "swap":
        monkeypatch.setattr(os, "open", swap)
    else:
        (bundle / name).unlink(missing_ok=True)
        (bundle / name).symlink_to(outside)
    with pytest.raises((ValueError, OSError)), snapshot(bundle.parent, raw):
        pytest.fail()
    assert not any(reads)


@pytest.mark.parametrize(
    "limits", [dict(max_entries=1), dict(max_depth=1), dict(max_bytes=4), dict(timeout=0)]
)
def test_limits(bundle, limits):
    (bundle / "sub/page").touch()
    with pytest.raises(ValueError, match="limit"):
        capture(bundle, **limits)
