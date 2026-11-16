"""Pinned, offline diagram backend discovery and validation (no downloads)."""

import json
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from types import SimpleNamespace

import pytest
from momotron_lib import diagram_backend as backend

pytestmark = pytest.mark.req("REQ-MOMO-009")


def package(root, name, version=None):
    root.mkdir(parents=True, exist_ok=True)
    (root / "package.json").write_text(
        json.dumps(
            {
                "name": name,
                "version": version or backend.PACKAGE_VERSIONS[name],
            }
        )
    )
    bundle = root / backend.BUNDLE_PATHS[name][0]
    bundle.parent.mkdir(parents=True, exist_ok=True)
    bundle.write_text(f"// {name} browser bundle")
    return backend._find_package(root, name, "global")


@pytest.fixture
def saved(tmp_path, monkeypatch):
    monkeypatch.setenv("MOMOTRON_DIAGRAM_CACHE", str(tmp_path / "cache"))
    cache = backend._cache()
    cache.mkdir(parents=True)
    packages = {name: package(tmp_path / "global" / name, name) for name in backend.PACKAGE_VERSIONS}
    config = {"browser": "chrome", "packages": packages, "executable_path": "/installed/chrome"}
    (cache / "renderer.json").write_text(json.dumps(config))
    return cache, config


@pytest.mark.parametrize("name", backend.PACKAGE_VERSIONS)
@pytest.mark.parametrize("version", ["0.0.1", "99.0.0", "18.31.1-beta"])
def test_discovery_rejects_incompatible_versions(tmp_path, name, version):
    assert package(tmp_path / name, name, version) is None


def test_global_pins_and_nested_mermaid_preferred(tmp_path, monkeypatch):
    global_root, cache = tmp_path / "global", tmp_path / "cache"
    bpmn = package(global_root / "bpmn-js", "bpmn-js")
    package(global_root / "mermaid", "mermaid", "11.0.0")
    mermaid = package(global_root / "@mermaid-js/mermaid-cli/node_modules/mermaid", "mermaid")
    monkeypatch.setattr(backend, "_global_root", lambda npm: global_root)
    monkeypatch.setattr(backend.subprocess, "run", lambda *a, **k: pytest.fail("unexpected install"))
    assert backend._setup_packages(cache) == {"bpmn-js": bpmn, "mermaid": mermaid}


def test_incompatible_globals_use_pinned_private_install(tmp_path, monkeypatch):
    global_root, cache = tmp_path / "global", tmp_path / "cache"
    cache.mkdir()
    for name in backend.PACKAGE_VERSIONS:
        package(global_root / name, name, "0.0.1")
        package(cache / "node_modules" / name, name, "0.0.1")
    monkeypatch.setattr(backend.shutil, "which", lambda name: "/tools/npm")
    monkeypatch.setattr(backend, "_global_root", lambda npm: global_root)
    calls = []

    def install(command, **kwargs):
        calls.append(command)
        assert kwargs["cwd"] == cache
        assert json.loads((cache / "package.json").read_text())["dependencies"] == backend.PACKAGE_VERSIONS
        for name in backend.PACKAGE_VERSIONS:
            package(cache / "node_modules" / name, name)

    monkeypatch.setattr(backend.subprocess, "run", install)
    selected = backend._setup_packages(cache)
    assert calls == [["/tools/npm", "install", "--ignore-scripts", "--no-audit", "--no-fund"]]
    assert all(p["origin"] == "cache" for p in selected.values())
    assert {name: p["version"] for name, p in selected.items()} == backend.PACKAGE_VERSIONS


def test_cached_pins_work_without_npm(tmp_path, monkeypatch):
    for name in backend.PACKAGE_VERSIONS:
        package(tmp_path / "node_modules" / name, name)
    monkeypatch.setattr(backend.shutil, "which", lambda name: None)
    selected = backend._setup_packages(tmp_path)
    assert all(p["origin"] == "cache" for p in selected.values())


def test_missing_packages_report_npm_requirement(tmp_path, monkeypatch):
    monkeypatch.setattr(backend.shutil, "which", lambda name: None)
    with pytest.raises(backend.DiagramError, match="Setup needs npm.*bpmn-js, mermaid"):
        backend._setup_packages(tmp_path)


def test_saved_selection_uses_recorded_bundles_and_browser(saved, monkeypatch):
    monkeypatch.setattr(
        backend.subprocess, "run", lambda *a, **k: pytest.fail("offline assets spawned a process")
    )
    bpmn, mermaid, options = backend._assets()
    assert "bpmn-js browser bundle" in bpmn
    assert "mermaid browser bundle" in mermaid
    assert options == {"executable_path": "/installed/chrome"}


@pytest.mark.parametrize(
    "damage", ["manifest-version", "saved-version", "bundle", "browser", "legacy", "missing"]
)
def test_saved_dependencies_fail_closed_with_setup_hint(saved, damage):
    cache, config = saved
    entry = config["packages"]["mermaid"]
    if damage == "manifest-version":
        package(Path(entry["root"]), "mermaid", "11.0.0")
    elif damage == "saved-version":
        entry["version"] = "11.0.0"
    elif damage == "bundle":
        Path(entry["bundle"]).unlink()
    elif damage == "browser":
        config["browser"] = "firefox"
    elif damage == "legacy":
        del config["packages"]
    (cache / "renderer.json").write_text(json.dumps(config))
    if damage == "missing":
        (cache / "renderer.json").unlink()
    with pytest.raises(
        backend.DiagramError, match="Offline renderer dependencies are missing or invalid"
    ) as error:
        backend._assets()
    assert "diagram_backend.py setup" in str(error.value)
    assert "slidetool" not in str(error.value)


@pytest.mark.parametrize(
    "kind,source",
    [
        ("mermaid", "graph TD; A-->B; click A 'https://example.com'"),
        ("mermaid", "%%{init: {}}%%\ngraph TD; A-->B"),
        ("mermaid", "---\nconfig: {}\n---\ngraph TD; A-->B"),
        ("mermaid", 'graph TD; A["<img src=x>"]'),
        ("mermaid", 'graph TD; A["url(https://example.com/a)"]'),
        ("bpmn", '<!DOCTYPE definitions [<!ENTITY x "value">]><definitions/>'),
        ("bpmn", "<definitions><script>alert(1)</script></definitions>"),
        ("bpmn", '<definitions href="https://example.com"/>'),
        ("bpmn", "<definitions/>"),
    ],
)
def test_unsafe_or_unlaid_out_source_rejected_before_dependencies(kind, source, monkeypatch):
    monkeypatch.setattr(backend, "_assets", lambda: pytest.fail("looked up dependencies before validation"))
    with pytest.raises(backend.DiagramError, match=r"diagram\[0\]"):
        backend.render_many([{"kind": kind, "source": source}])


def test_finalization_preserves_renderer_node_identifiers_and_attribution():
    svg = f'<svg xmlns="{backend.SVG_NS}" viewBox="0 0 100 100"><g data-element-id="Task_1" id="flowchart-A-0"/></svg>'
    watermark = f'<svg xmlns="{backend.SVG_NS}"><path d="M0 0"/></svg>'
    for kind in ("bpmn", "mermaid"):
        result = backend._finish_svg(svg, kind, watermark)
        root = ET.fromstring(result)
        node = root.find(f"{{{backend.SVG_NS}}}g")
        assert node is not None
        assert node.attrib == {"data-element-id": "Task_1", "id": "flowchart-A-0"}
        assert ("Powered by bpmn.io" in result) == (kind == "bpmn")


def test_setup_provisions_script_environment(monkeypatch):
    calls = []
    monkeypatch.setattr(backend.shutil, "which", lambda name: "/tools/uv")
    monkeypatch.setattr(backend.subprocess, "run", lambda command, **kwargs: calls.append((command, kwargs)))
    backend._setup("chrome")
    assert calls == [
        (
            [
                "/tools/uv",
                "run",
                "--script",
                str(Path(backend.__file__).resolve()),
                "_setup",
                "--browser",
                "chrome",
            ],
            {"check": True},
        )
    ]
    assert 'dependencies = ["playwright==1.58.0"]' in Path(backend.__file__).read_text()


def test_render_worker_fallback_is_offline(saved, monkeypatch):
    monkeypatch.setitem(sys.modules, "playwright.sync_api", None)
    monkeypatch.setattr(backend.shutil, "which", lambda name: "/tools/uv")
    calls = []

    def worker(command, **kwargs):
        calls.append(command)
        assert json.loads(kwargs["input"]) == [{"kind": "mermaid", "source": "graph TD; A-->B"}]
        return subprocess.CompletedProcess(command, 0, '["<svg/>"]', "")

    monkeypatch.setattr(backend.subprocess, "run", worker)
    assert backend.render_many([{"kind": "mermaid", "source": "graph TD; A-->B"}]) == ["<svg/>"]
    assert calls == [
        ["/tools/uv", "run", "--offline", "--script", str(Path(backend.__file__).resolve()), "_worker"]
    ]


def test_auto_setup_prefers_installed_chrome_without_download(monkeypatch):
    launches = []

    def launch(**kwargs):
        launches.append(kwargs)
        return SimpleNamespace(close=lambda: None)

    class Playwright:
        def __enter__(self):
            return SimpleNamespace(chromium=SimpleNamespace(launch=launch))

        def __exit__(self, *args):
            pass

    monkeypatch.setitem(sys.modules, "playwright.sync_api", SimpleNamespace(sync_playwright=Playwright))
    monkeypatch.setattr(backend, "_chrome_paths", lambda: [])
    monkeypatch.setattr(backend.subprocess, "run", lambda *a, **k: pytest.fail("unexpected browser download"))
    assert backend._setup_browser("auto") == {"browser": "chrome"}
    assert len(launches) == 1 and launches[0]["channel"] == "chrome"


def test_cache_namespace(tmp_path, monkeypatch):
    monkeypatch.delenv("MOMOTRON_DIAGRAM_CACHE", raising=False)
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    assert backend._cache() == tmp_path / "momotron" / "diagrams" / backend.CACHE_VERSION
    monkeypatch.setenv("MOMOTRON_DIAGRAM_CACHE", str(tmp_path / "custom"))
    assert backend._cache() == tmp_path / "custom" / backend.CACHE_VERSION
