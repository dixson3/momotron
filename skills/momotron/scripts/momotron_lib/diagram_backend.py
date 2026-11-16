#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = ["playwright==1.58.0"]
# ///
"""Offline Momotron diagram backend. Copyright 2026 James Dixson. MIT licensed.

Provision explicitly (global packages and installed Chrome preferred):
    uv run skills/momotron/scripts/momotron_lib/diagram_backend.py setup
Require Google Chrome: append --browser chrome to setup.
Force Playwright Chromium: append --browser chromium to setup.
Render one source:
    uv run --offline skills/momotron/scripts/momotron_lib/diagram_backend.py render bpmn input.bpmn -o output.svg
Render JSON batch:
    uv run --offline skills/momotron/scripts/momotron_lib/diagram_backend.py render --batch diagrams.json -o rendered.json

Public API: render_many([{"kind": "mermaid", "source": "classDiagram\\nclass Example"}]).
The batch CLI accepts/returns JSON arrays; '-' means stdin/stdout. BPMN requires
explicit BPMN DI coordinates. Import warnings are written to stderr. No auto layout.
MOMOTRON_DIAGRAM_CACHE overrides the user cache directory. All npm package files,
including licenses/notices and the generated package-lock.json, are retained there.
Global packages are used in place; renderer.json records their paths and versions.
Playwright drives both Chrome and Chromium; only Chromium may need a browser download.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import shutil
import subprocess
import sys
import warnings
import xml.etree.ElementTree as ET
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

BPMN_VERSION = "18.31.1"
MERMAID_VERSION = "12.3.0"
TIMEOUT = 30
SVG_NS = "http://www.w3.org/2000/svg"
DI_NS = "http://www.omg.org/spec/BPMN/20100524/DI"
CACHE_VERSION = f"bpmn-{BPMN_VERSION}_mermaid-{MERMAID_VERSION}_pw-1.58.0"
PACKAGE_VERSIONS = {"bpmn-js": BPMN_VERSION, "mermaid": MERMAID_VERSION}
BUNDLE_PATHS = {
    "bpmn-js": ("dist/bpmn-viewer.production.min.js", "dist/bpmn-viewer.development.js"),
    "mermaid": ("dist/mermaid.min.js",),
}


class DiagramError(Exception):
    """Invalid diagram, missing offline dependencies, or rendering failure."""


def _cache() -> Path:
    base = Path(os.environ.get("XDG_CACHE_HOME", str(Path.home() / ".cache")))
    return Path(os.environ.get("MOMOTRON_DIAGRAM_CACHE", str(base / "momotron" / "diagrams"))) / CACHE_VERSION


def _setup_hint() -> str:
    return f"Run: uv run {Path(__file__).resolve()} setup (or setup --browser chrome for installed Google Chrome)."


def _validate(diagrams: list[dict[str, str]]) -> None:
    if not isinstance(diagrams, list):
        raise DiagramError("diagrams must be a list")
    for index, diagram in enumerate(diagrams):
        kind = diagram.get("kind") if isinstance(diagram, dict) else None
        prefix = f"diagram[{index}] ({kind}): "
        if kind not in ("mermaid", "bpmn"):
            raise DiagramError(prefix + "kind must be 'mermaid' or 'bpmn'")
        source = diagram.get("source")
        if not isinstance(source, str) or not source.strip():
            raise DiagramError(prefix + "source must be a nonempty string")
        # Mermaid is a textual DSL; BPMN is validated structurally after XML parsing
        # so harmless words such as "src=" in a task label are not mistaken for attributes.
        if kind == "mermaid":
            if re.search(
                r"<(?:\w+:)?(?:script|image|img|iframe|foreignObject)\b|\b(?:src|href)\s*=|@import|url\s*\(",
                source,
                re.IGNORECASE,
            ):
                raise DiagramError(prefix + "external assets and embedded active content are unsupported")
            if re.search(
                r"(?:https?:|file:|data:|javascript:|//)|%%\s*\{|^\s*---|^\s*click\s|\bimg\s*:",
                source,
                re.IGNORECASE | re.MULTILINE,
            ):
                raise DiagramError(
                    prefix + "links, external assets and configuration overrides are unsupported"
                )
        else:
            if re.search(r"<!DOCTYPE|<!ENTITY", source, re.IGNORECASE):
                raise DiagramError(prefix + "XML DTDs and entities are unsupported")
            try:
                root = ET.fromstring(source)  # noqa: S314 -- DTD/entity declarations rejected above.
            except ET.ParseError as exc:
                raise DiagramError(prefix + f"invalid BPMN XML: {exc}") from exc
            for element in root.iter():
                tag = element.tag.rsplit("}", 1)[-1].lower()
                attrs = {key.rsplit("}", 1)[-1].lower(): value for key, value in element.attrib.items()}
                if (
                    tag in {"script", "image", "img", "iframe", "foreignobject"}
                    or any(key in {"src", "href"} or key.startswith("on") for key in attrs)
                    or any(
                        re.search(r"@import|url\s*\(", value, re.I)
                        for key, value in attrs.items()
                        if key == "style"
                    )
                ):
                    raise DiagramError(prefix + "external assets and embedded active content are unsupported")
            plane = root.find(f".//{{{DI_NS}}}BPMNPlane")
            if plane is None or not list(plane):
                raise DiagramError(
                    prefix + "missing BPMN DI coordinates; explicit layout is required (no auto layout)"
                )
            for shape in plane.findall(f"{{{DI_NS}}}BPMNShape"):
                bounds = shape.find("{http://www.omg.org/spec/DD/20100524/DC}Bounds")
                try:
                    if bounds is None:
                        raise ValueError("missing Bounds")
                    values = [float(bounds.attrib[key]) for key in ("x", "y", "width", "height")]
                    if not all(math.isfinite(value) for value in values) or min(values[2:]) <= 0:
                        raise ValueError("invalid Bounds")
                except (ValueError, KeyError) as exc:
                    raise DiagramError(
                        prefix + f"invalid BPMN DI for {shape.get('id')}: explicit Bounds required"
                    ) from exc
            for edge in plane.findall(f"{{{DI_NS}}}BPMNEdge"):
                points = edge.findall("{http://www.omg.org/spec/DD/20100524/DI}waypoint")
                try:
                    if len(points) < 2 or not all(
                        math.isfinite(float(point.attrib[key])) for point in points for key in ("x", "y")
                    ):
                        raise ValueError("invalid waypoints")
                except (ValueError, KeyError) as exc:
                    raise DiagramError(
                        prefix + f"invalid BPMN DI for {edge.get('id')}: explicit waypoints required"
                    ) from exc


def _assets() -> tuple[str, str, dict[str, str]]:
    cache = _cache()
    try:
        config = json.loads((cache / "renderer.json").read_text())
        if not isinstance(config, dict):
            raise ValueError("invalid renderer configuration")
        packages = config["packages"]
        bundles = {}
        for name, pinned in PACKAGE_VERSIONS.items():
            saved = packages[name]
            found = _find_package(Path(saved["root"]), name, saved["origin"])
            if found is None or saved["version"] != pinned or found["bundle"] != saved["bundle"]:
                raise ValueError(f"{name} must have the saved bundle and version {pinned}")
            bundles[name] = Path(found["bundle"]).read_text()
        bpmn, mermaid = bundles["bpmn-js"], bundles["mermaid"]
        browser = config["browser"]
        if browser not in ("chromium", "chrome") or not bpmn.strip() or not mermaid.strip():
            raise ValueError("invalid renderer configuration")
        options = {}
        if browser == "chrome":
            options = (
                {"executable_path": config["executable_path"]}
                if config.get("executable_path")
                else {"channel": "chrome"}
            )
        return bpmn, mermaid, options
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise DiagramError(f"Offline renderer dependencies are missing or invalid. {_setup_hint()}") from exc


def _finish_svg(svg: str, kind: str, watermark: str = "") -> str:
    if re.search(r"<!DOCTYPE|<!ENTITY", svg, re.IGNORECASE):
        # bpmn-js emits a fixed SVG 1.1 public doctype; ElementTree never fetches it.
        svg = re.sub(
            r'<!DOCTYPE svg PUBLIC "-//W3C//DTD SVG 1.1//EN" "http://www.w3.org/Graphics/SVG/1.1/DTD/svg11.dtd">',
            "",
            svg,
        )
        if re.search(r"<!DOCTYPE|<!ENTITY", svg, re.IGNORECASE):
            raise DiagramError("unsupported SVG DTD or entity declaration")
    root = ET.fromstring(svg)  # noqa: S314 -- DTD/entity declarations rejected above.
    if root.tag != f"{{{SVG_NS}}}svg":
        raise DiagramError("renderer did not return SVG")
    for element in root.iter():
        tag = element.tag.rsplit("}", 1)[-1]
        if tag in ("script", "foreignObject", "image", "iframe"):
            raise DiagramError(f"unsupported SVG element: {tag}")
        for key, value in element.attrib.items():
            local_key = key.rsplit("}", 1)[-1].lower()
            if local_key.startswith("on") or (local_key in ("href", "src") and not value.startswith("#")):
                raise DiagramError("SVG contains an external reference or active content")
        for value in [*element.attrib.values(), element.text or ""]:
            urls = re.findall(r"url\((.*?)\)", value, re.IGNORECASE)
            if re.search(r"@import", value, re.IGNORECASE) or any(
                not url.strip().strip("\"'").startswith("#") for url in urls
            ):
                raise DiagramError("SVG contains an external stylesheet or asset")
    # Explicit background also works when the SVG is decoded as an image.
    x, y, width, height = map(float, root.attrib["viewBox"].replace(",", " ").split())
    footer = 38 if kind == "bpmn" else 0
    width = max(width, 220) if footer else width
    root.set("viewBox", f"{x:g} {y:g} {width:g} {height + footer:g}")
    root.set("width", f"{width:g}")
    root.set("height", f"{height + footer:g}")
    root.insert(
        0,
        ET.Element(
            f"{{{SVG_NS}}}rect",
            {
                "x": str(x),
                "y": str(y),
                "width": str(width),
                "height": str(height + footer),
                "fill": "white",
            },
        ),
    )
    if footer:
        if not watermark or "<!" in watermark:
            raise DiagramError("BPMN renderer did not supply its attribution watermark")
        logo = ET.fromstring(watermark)  # noqa: S314 -- trusted bundle DOM without declarations.
        logo.set("x", str(x + width - 61))
        logo.set("y", str(y + height + 8))
        logo.set("color", "#333")
        root.append(logo)
        label = ET.SubElement(
            root,
            f"{{{SVG_NS}}}text",
            {
                "x": str(x + width - 70),
                "y": str(y + height + 23),
                "text-anchor": "end",
                "font-family": "sans-serif",
                "font-size": "12",
                "fill": "#333",
            },
        )
        label.text = "Powered by bpmn.io"
    ET.register_namespace("", SVG_NS)
    return ET.tostring(root, encoding="unicode")


_RENDER_JS = r"""async ({kind, source, index, timeout}) => {
    let timer;
    const work = async () => {
        if (kind === 'mermaid') {
            mermaid.initialize({startOnLoad:false, securityLevel:'strict',
                theme:'default', fontFamily:'sans-serif', htmlLabels:false,
                flowchart:{htmlLabels:false}, themeVariables:{background:'#ffffff'}});
            const result = await mermaid.render('diagram_' + index, source);
            return {svg:result.svg, warnings:[]};
        }
        const viewer = new BpmnJS({container:'#canvas',
            textRenderer:{defaultStyle:{fontFamily:'sans-serif'}, externalStyle:{fontFamily:'sans-serif'}}});
        try {
            const imported = await viewer.importXML(source);
            const result = await viewer.saveSVG();
            return {svg:result.svg, watermark:document.querySelector('.bjs-powered-by svg')?.outerHTML,
                warnings:(imported.warnings || []).map(w => w.message || String(w))};
        } finally { viewer.destroy(); }
    };
    try {
        return await Promise.race([work(), new Promise((_, reject) => {
            timer = setTimeout(() => reject(new Error('render timed out')), timeout);
        })]);
    } finally { clearTimeout(timer); }
}"""


def _render_local(diagrams: list[dict[str, str]]) -> list[str]:
    from playwright.sync_api import sync_playwright

    bpmn, mermaid, browser_options = _assets()
    output = []
    index, kind = 0, diagrams[0]["kind"]
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(
                channel=browser_options.get("channel"),
                executable_path=browser_options.get("executable_path"),
                timeout=TIMEOUT * 1000,
            )
            try:
                context = browser.new_context(service_workers="block", offline=True)
                context.route("**/*", lambda route: route.abort())
                for index, diagram in enumerate(diagrams):
                    kind = diagram["kind"]
                    page = context.new_page()
                    page.set_default_timeout(TIMEOUT * 1000)
                    try:
                        page.set_content(
                            "<html><head><style>body{margin:0;background:white;font-family:sans-serif} "
                            "#canvas{width:1600px;height:1200px}</style></head>"
                            '<body><div id="canvas"></div></body></html>'
                        )
                        page.add_script_tag(content=bpmn if kind == "bpmn" else mermaid)
                        rendered = page.evaluate(
                            _RENDER_JS,
                            {
                                **diagram,
                                "index": index,
                                "timeout": TIMEOUT * 1000,
                            },
                        )
                        for warning in rendered["warnings"]:
                            warnings.warn(f"diagram[{index}] ({kind}): {warning}", stacklevel=2)
                        output.append(_finish_svg(rendered["svg"], kind, rendered.get("watermark", "")))
                    finally:
                        page.close()
            finally:
                browser.close()
    except Exception as exc:
        raise DiagramError(f"diagram[{index}] ({kind}): {exc}\n{_setup_hint()}") from exc
    return output


def render_many(diagrams: list[dict[str, str]]) -> list[str]:
    """Render a batch in one offline browser; failures identify the zero-based item."""
    _validate(diagrams)
    if not diagrams:
        return []
    _assets()
    # Always isolate browser execution: bounds even a CPU-bound JS parser and also
    # works when the caller uses an asyncio loop. The private worker never redispatches.
    command = [sys.executable, str(Path(__file__).resolve()), "_worker"]
    try:
        import playwright.sync_api  # noqa: F401

        if version("playwright") != "1.58.0":
            raise ImportError("Use the provisioned Playwright version")
    except (ImportError, PackageNotFoundError):
        uv = shutil.which("uv")
        if not uv:
            raise DiagramError(f"Playwright is unavailable and uv was not found. {_setup_hint()}") from None
        command = [uv, "run", "--offline", "--script", str(Path(__file__).resolve()), "_worker"]
    try:
        result = subprocess.run(  # noqa: S603 -- fixed worker command; input uses stdin.
            command,
            input=json.dumps(diagrams),
            capture_output=True,
            text=True,
            timeout=TIMEOUT * (len(diagrams) + 2),
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise DiagramError(f"Diagram worker failed or exceeded its batch timeout: {exc}") from exc
    if result.returncode:
        raise DiagramError(result.stderr.strip() + "\n" + _setup_hint())
    if result.stderr:
        sys.stderr.write(result.stderr)
    try:
        return json.loads(result.stdout)
    except ValueError as exc:
        raise DiagramError("Diagram worker returned invalid JSON") from exc


def _find_package(root: Path, name: str, origin: str) -> dict[str, str] | None:
    """Discover an installed package with a standalone browser bundle, retaining its notices."""
    try:
        manifest = json.loads((root / "package.json").read_text())
        if (
            not isinstance(manifest, dict)
            or manifest.get("name") != name
            or manifest.get("version") != PACKAGE_VERSIONS[name]
        ):
            return None
        for relative in BUNDLE_PATHS[name]:
            bundle = root / relative
            if bundle.is_file() and bundle.stat().st_size:
                return {
                    "root": str(root.resolve()),
                    "bundle": str(bundle.resolve()),
                    "version": manifest["version"],
                    "origin": origin,
                }
    except (OSError, ValueError, TypeError):
        return None
    return None


def _global_root(npm: str | None) -> Path | None:
    if not npm:
        return None
    try:
        result = subprocess.run(  # noqa: S603 -- local package discovery; fixed npm arguments.
            [npm, "root", "--global"],
            capture_output=True,
            text=True,
            check=True,
            timeout=15,
        )
        path = Path(result.stdout.strip())
        return path if path.is_absolute() and path.is_dir() else None
    except (OSError, subprocess.SubprocessError):
        print("Could not query global npm packages; checking the private cache.")
        return None


def _setup_packages(cache: Path) -> dict[str, dict[str, str]]:
    npm = shutil.which("npm")
    global_root = _global_root(npm)
    selected: dict[str, dict[str, str]] = {}
    missing = []
    for name, pinned in PACKAGE_VERSIONS.items():
        candidates = [global_root / name] if global_root else []
        if global_root and name == "mermaid":
            # npm may keep Mermaid under a globally installed Mermaid CLI rather than hoist it.
            candidates.append(global_root / "@mermaid-js/mermaid-cli/node_modules/mermaid")
        found = next(
            (package for root in candidates if (package := _find_package(root, name, "global"))), None
        )
        if found is None:
            found = _find_package(cache / "node_modules" / name, name, "cache")
            if found and found["version"] != pinned:
                found = None
        if found:
            selected[name] = found
        else:
            missing.append(name)
    if missing:
        if not npm:
            raise DiagramError(f"Setup needs npm to install missing packages: {', '.join(missing)}")
        # Preserve already selected cached packages when npm reconciles this private installation.
        dependencies = {
            name: pinned
            for name, pinned in PACKAGE_VERSIONS.items()
            if name in missing or selected[name]["origin"] == "cache"
        }
        (cache / "package.json").write_text(
            json.dumps({"private": True, "dependencies": dependencies}, indent=2) + "\n"
        )
        print("Installing missing renderer packages: " + ", ".join(missing), flush=True)
        subprocess.run(  # noqa: S603 -- explicit setup; install only this private manifest.
            [npm, "install", "--ignore-scripts", "--no-audit", "--no-fund"],
            cwd=cache,
            check=True,
            timeout=300,
        )
        for name in missing:
            found = _find_package(cache / "node_modules" / name, name, "cache")
            if found is None or found["version"] != PACKAGE_VERSIONS[name]:
                raise DiagramError(f"Installed {name} does not contain the expected pinned browser bundle")
            selected[name] = found
    for name, package in selected.items():
        print(f"{name} {package['version']}: {package['origin']} ({package['root']})")
    return selected


def _chrome_paths() -> list[str]:
    candidates = [shutil.which(name) for name in ("google-chrome", "google-chrome-stable", "chrome")]
    candidates.append(str(Path.home() / "Applications/Google Chrome.app/Contents/MacOS/Google Chrome"))
    return list(dict.fromkeys(path for path in candidates if path and Path(path).is_file()))


def _setup_browser(browser: str) -> dict[str, str]:
    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright:
        chrome_errors = []
        if browser in ("auto", "chrome"):
            # Playwright's channel locates Chrome in the usual macOS, Windows and Linux locations.
            for executable in [None, *_chrome_paths()]:
                try:
                    installed = playwright.chromium.launch(
                        channel="chrome" if executable is None else None,
                        executable_path=executable,
                        timeout=TIMEOUT * 1000,
                    )
                    installed.close()
                    print(f"Browser: installed Google Chrome ({executable or 'chrome channel'})")
                    return {"browser": "chrome", **({"executable_path": executable} if executable else {})}
                except Exception as exc:
                    chrome_errors.append(str(exc))
            if browser == "chrome":
                raise DiagramError(
                    "Google Chrome could not be launched; no browser was downloaded.\n"
                    + "\n".join(chrome_errors)
                )
            print("Google Chrome unavailable; checking Playwright Chromium.")
        try:
            installed = playwright.chromium.launch(timeout=TIMEOUT * 1000)
            installed.close()
            print("Browser: existing Playwright Chromium")
        except Exception:
            print("Provisioning Playwright Chromium (no usable Chrome or cached Chromium).", flush=True)
            subprocess.run(
                [sys.executable, "-m", "playwright", "install", "chromium"], check=True, timeout=300
            )
            installed = playwright.chromium.launch(timeout=TIMEOUT * 1000)
            installed.close()
            print("Browser: downloaded Playwright Chromium")
        return {"browser": "chromium"}


def _setup(browser: str = "auto") -> None:
    """Provision this script's exact Python dependencies even when called as a library."""
    uv = shutil.which("uv")
    if not uv:
        raise DiagramError(f"Momotron setup requires uv. {_setup_hint()}")
    try:
        subprocess.run(
            [uv, "run", "--script", str(Path(__file__).resolve()), "_setup", "--browser", browser],
            check=True,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise DiagramError(f"Momotron dependency setup failed: {exc}") from exc


def _setup_local(browser: str = "auto") -> None:
    cache = _cache()
    cache.mkdir(parents=True, exist_ok=True)
    try:
        packages = _setup_packages(cache)
        config = {**_setup_browser(browser), "packages": packages}
        (cache / "renderer.json").write_text(json.dumps(config, indent=2) + "\n")
    except Exception as exc:
        raise DiagramError(f"Setup failed: {exc}") from exc
    print(f"Renderer ready: {cache}")


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    commands = parser.add_subparsers(dest="command", required=True)
    setup = commands.add_parser(
        "setup", help="discover local dependencies; download only missing packages/browser"
    )
    setup.add_argument(
        "--browser",
        choices=("auto", "chromium", "chrome"),
        default="auto",
        help="auto prefers installed Chrome, then cached/downloaded Chromium (default: auto)",
    )
    render = commands.add_parser("render", help="render source to SVG or a JSON batch to a JSON array")
    render.add_argument("input", nargs="?", default="-", help="kind or input file; '-' means stdin")
    render.add_argument("source", nargs="?", help="input file when kind is positional")
    render.add_argument("--kind", choices=("bpmn", "mermaid"))
    render.add_argument("--batch", action="store_true")
    render.add_argument("-o", "--output", default="-")
    provision = commands.add_parser("_setup", help=argparse.SUPPRESS)
    provision.add_argument("--browser", choices=("auto", "chromium", "chrome"), default="auto")
    commands.add_parser("_worker", help=argparse.SUPPRESS)
    args = parser.parse_args()
    try:
        if args.command == "setup":
            _setup(args.browser)
        elif args.command == "_setup":
            _setup_local(args.browser)
        elif args.command == "_worker":
            diagrams = json.load(sys.stdin)
            _validate(diagrams)
            print(json.dumps(_render_local(diagrams) if diagrams else []))
        else:
            if args.input in ("bpmn", "mermaid") and not args.kind and not args.batch:
                args.kind, args.input = args.input, args.source or "-"
            elif args.source is not None:
                parser.error("use render KIND INPUT or render --kind KIND INPUT")
            if args.batch == bool(args.kind):
                parser.error("render requires exactly one of --kind or --batch")
            source = sys.stdin.read() if args.input == "-" else Path(args.input).read_text()
            diagrams = json.loads(source) if args.batch else [{"kind": args.kind, "source": source}]
            result = render_many(diagrams)
            text = json.dumps(result) if args.batch else result[0]
            if args.output == "-":
                print(text)
            else:
                Path(args.output).write_text(text + "\n")
    except (DiagramError, OSError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
