"""Offline repository gate. See CONTRIBUTING.md for the separate review step."""

import argparse
import base64
import hashlib
import json
import re
import shlex
import subprocess
import sys
import tarfile
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path
from urllib.parse import unquote

ROOT = Path(__file__).resolve().parents[1]
TOOLS = Path("skills/momotron/tools/scripts")
POLICY = Path(".momotron/policy.json")
FIXTURE = Path("checks/policy.candidate.json")
REVIEW = Path("checks/impact.json")
AREAS = (
    "decisions",
    "specifications",
    "tests",
    "operators",
    "api",
    "configuration",
    "examples",
    "reader",
    "migration",
    "release",
)


def require(condition, message):
    if not condition:
        raise ValueError(message)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def git(root, *args):
    return subprocess.check_output(["git", *args], cwd=root)


def policy(root, candidate):
    proposed = (root / FIXTURE).read_bytes()
    selected = (root / (FIXTURE if candidate else POLICY)).read_bytes()
    require(selected == proposed, "active .momotron/policy.json differs from reviewed candidate")
    data = json.loads(selected)
    require(data["schema"] == "momotron-policy/1" and data["gates"] == [], "invalid schema or gates")
    expected = {
        "adr-sync": {"index": "docs/adr/README.md", "adr_dir": "docs/adr"},
        "docs-sync": {"index": "docs/specs/README.md", "root": "docs"},
    }
    require(len(data["rules"]) == 2, "expected two mandatory rules")
    for rule in data["rules"]:
        require(
            rule["scope"] == "repo" and rule["strength"] == "must" and rule["select"] == {"kind": "epic"},
            f"wrong boundary for {rule['id']}",
        )
        require(rule["params"] == expected.pop(rule["hook"]), f"wrong paths for {rule['id']}")
        if rule["hook"] == "docs-sync":
            require("SPEC" in rule["text"], "missing SPEC assessment")
    require(
        data["format"]
        == [{"match": ["*.py"], "command": ["uv", "run", "--quiet", "ruff", "format", "--force-exclude"]}],
        "Ruff policy drift",
    )
    return sha(selected)


def tool(root, name, *args):
    result = subprocess.run(
        [sys.executable, str(TOOLS / name), *args], cwd=root, capture_output=True, text=True
    )
    require(result.returncode == 0, f"{name}: {result.stdout} {result.stderr}")
    return json.loads(result.stdout)


def decisions(root):
    directory = root / "docs/adr"
    files = sorted(directory.glob("[0-9]*.md"))
    require(files, "empty ADR inventory")
    index = (directory / "README.md").read_text()
    numbered = {}
    for path in files:
        match = re.fullmatch(r"(\d{4})-[a-z0-9-]+\.md", path.name)
        if not match:
            raise ValueError(f"invalid ADR filename {path}")
        number = match[1]
        require(number not in numbered, f"duplicate ADR {number}")
        numbered[number] = path
        body = path.read_text()
        title = re.match(rf"^# {number} [—-] (.+)\n", body)
        require(title and f"[{title[1]}]({path.name})" in index, f"orphan or mismatched title {path}")
        status = re.search(r"^\*\*ADR-(\d{3,}) · ([^·]+) ·", body, re.M)
        require(
            status
            and int(status[1]) == int(number)
            and status[2].strip()
            in {
                "Accepted and implemented",
                "Historical trial policy",
                "Superseded",
                "Amended",
                "Deprecated",
                "Rejected",
                "Proposed",
            },
            f"invalid status or ID {path}",
        )
        for state, marker in [("Superseded", "Superseded by"), ("Amended", "Amended by")]:
            linked = re.search(rf"^{marker}: ", body, re.M) is not None
            if status and status[2].strip() == state:
                require(linked, f"missing {marker} link in {path}")
            if linked:
                allowed = {state, "Superseded"} if state == "Amended" else {state}
                require(status and status[2].strip() in allowed, f"status conflicts with {marker} in {path}")
        for relation, other in [
            ("Supersedes", "Superseded by"),
            ("Amends", "Amended by"),
            ("Superseded by", "Supersedes"),
            ("Amended by", "Amends"),
        ]:
            for ref in re.findall(rf"^{relation}: (.*)$", body, re.M):
                link = re.fullmatch(r"\[ADR-(\d+)\]\((\d{4}-[\w-]+\.md)\)", ref)
                if not link or int(link[1]) != int(link[2][:4]) or link[2] == path.name:
                    raise ValueError(f"invalid {relation} in {path}")
                target = directory / link[2]
                require(
                    target.is_file()
                    and f"{other}: [ADR-{int(number):03}]({path.name})" in target.read_text().splitlines(),
                    f"missing reciprocal {other} in {target}",
                )
    result = tool(root, "adr_index_check.py", "--index", "docs/adr/README.md", "--adr-dir", "docs/adr")
    require(result["adrs"] == len(files) and result["ok"], "ADR inventory disagrees with bundled checker")
    return len(files)


def anchors(body):
    ids = set(re.findall(r'\bid="([^"]+)"', body))
    for title in re.findall(r"^#+ (.+)$", body, re.M):
        title = re.sub(r"\[([^]]*)\]\([^)]+\)", r"\1", title)
        slug = re.sub(r"[^\w -]", "", title.lower()).replace(" ", "-")
        ids.add(slug)
    return ids


def fragments(root):
    # Snapshot pages have their original heading dialect and frozen links.
    pages = [root / "README.md", root / "CONTRIBUTING.md", *sorted((root / "docs").rglob("*.md"))]
    for page in pages:
        if page.relative_to(root).parts[:2] == ("docs", "plans"):
            continue
        prose = re.sub(r"`[^`\n]*`", "", page.read_text())
        for url in re.findall(r"\]\(([^)\s]+)\)", prose):
            name, _, fragment = unquote(url).partition("#")
            if page.parent == root and ":" not in name and name:
                require((root / name).exists(), f"{page}: broken link {url}")
            if not fragment:
                continue
            if ":" in name or name.startswith("../.momotron/") or (name and not name.endswith(".md")):
                continue
            target = page.parent / name if name else page
            require(
                target.is_file() and fragment in anchors(target.read_text()), f"{page}: broken fragment {url}"
            )
    old = git(root, "show", "99b23b1:docs/architecture.md").decode()
    overview = (root / "docs/architecture.md").read_text()
    for title in re.findall(r"^##+ (.+)$", old, re.M):
        require(f" {title}\n" in overview, f"missing legacy heading {title}")
    tool(root, "md_link_check.py", "--root", "docs")


def reader(root, review):
    source = root / "docs/how-momotron-works.md"
    html = source.with_suffix(".html").read_bytes()
    require(base64.b64encode(source.read_bytes()) in html, "stale reader: embedded Markdown differs")
    diagrams = re.findall(r'```mermaid src="([^"]+)"', source.read_text())
    images = re.findall(rb"data:image/svg\+xml;base64,([\w+/=]+)", html)
    require(diagrams and len(diagrams) == len(images), "stale reader: missing diagram")
    for name, image in zip(diagrams, images, strict=True):
        svg = ET.fromstring(base64.b64decode(image, validate=True))
        require(svg.get("viewBox") and svg.tag.endswith("svg"), f"invalid embedded SVG {name}")
        require(
            review["figures"].get(name) == [sha((source.parent / name).read_bytes()), sha(image)],
            f"stale reader: re-render and review {name}",
        )


def inventory(scripts):
    result = subprocess.check_output(
        [sys.executable, "-IB", str(Path(__file__).resolve()), "--parser", str(scripts)], text=True
    )
    return json.loads(result)


def parser_inventory(scripts):
    sys.path.insert(0, str(scripts))
    from momotron_lib.cli import build_parser

    records = {}

    def walk(parser, prefix):
        records[prefix] = parser.description
        for action in parser._actions:
            for flag in action.option_strings:
                records[f"{prefix} {flag}"] = [
                    str(action.default),
                    action.required,
                    action.nargs,
                    action.help,
                    list(action.choices) if action.choices is not None else None,
                ]
            if not action.option_strings and isinstance(action.choices, (tuple, list)):
                for value in action.choices:
                    records[f"{prefix} {value}"] = action.help
            if isinstance(action, argparse._SubParsersAction):
                for key, child in action.choices.items():
                    walk(child, prefix + " " + key)

    walk(build_parser(), "momotron")
    print(json.dumps(records, sort_keys=True, default=str))


def public_delta(root, base):
    path = "skills/momotron/scripts"
    with tempfile.TemporaryDirectory() as folder:
        with subprocess.Popen(["git", "archive", base, path], cwd=root, stdout=subprocess.PIPE) as proc:
            with tarfile.open(fileobj=proc.stdout, mode="r|") as archive:
                archive.extractall(folder, filter="data")
            require(proc.wait() == 0, "cannot read base CLI")
        before = inventory(Path(folder) / path)
    after = inventory(root / path)
    return {
        key: after.get(key)
        for key in sorted(before.keys() | after.keys())
        if key not in after or key not in before or before[key] != after[key]
    }


def examples(root):
    names = inventory(root / "skills/momotron/scripts")
    for path in [
        root / "README.md",
        *sorted((root / "docs/specs").glob("*.md")),
        root / "docs/local-supervision.md",
        root / "docs/graph-runtime.md",
    ]:
        for line in path.read_text().replace("\\\n", " ").splitlines():
            for example in re.findall(r"(?:^|`)momotron ([a-z][a-z-]*(?: [^`|;]*)?)(?:`|$)", line):
                words = shlex.split(example, comments=True)
                command = "momotron " + words[0]
                require(command in names, f"{path}: stale example {command}")
                positional = False
                values = 0
                for word in words[1:]:
                    if word in {"--", ">", ">>", "&&"}:
                        break
                    if values and not word.startswith("--"):
                        values -= 1
                        continue
                    if not positional and command + " " + word in names and not word.startswith("-"):
                        command += " " + word
                    elif word.startswith("--"):
                        option = word.split("=")[0].rstrip(".,")
                        scopes = (command, command.rpartition(" ")[0], "momotron")
                        flag = next(
                            (f"{scope} {option}" for scope in scopes if f"{scope} {option}" in names), None
                        )
                        if flag is None:
                            raise ValueError(f"{path}: stale example {command} {option}")
                        arity = names[flag][2]
                        values = 0 if "=" in word else (arity if isinstance(arity, int) else 1)
                    elif (
                        not positional
                        and re.fullmatch("[a-z][a-z-]+", word)
                        and any(k.startswith(command + " ") and k.split()[-1][0] != "-" for k in names)
                    ):
                        raise ValueError(f"{path}: stale example {command} {word}")
                    else:
                        positional = True


def candidate_digest(root, base, policy_sha):
    files = git(root, "ls-files", "-co", "--exclude-standard", "-z").decode().strip("\0").split("\0")
    evidence = {"base": base, "policy": policy_sha}
    for path in sorted(files):
        if path in (str(REVIEW), str(POLICY), str(FIXTURE)):
            continue
        item = root / path
        if item.is_file():
            evidence[path] = sha(item.read_bytes())
    return sha(json.dumps(evidence, sort_keys=True).encode())


def checked_paths(root, base):
    paths = set()
    for args in [("diff", "--name-only", "-z", base, "--"), ("ls-files", "-o", "--exclude-standard", "-z")]:
        paths.update(git(root, *args).decode().split("\0"))
    return {name for name in paths if name and name != str(REVIEW)}


def review_impact(root, review, changes, digest, paths=None):
    for key in changes:
        mapping = review["surface"].get(key)
        require(mapping, f"missing SPEC, requirement and public test for {key}")
        spec, req, test = mapping
        row = next(
            (
                line
                for line in (root / "docs/requirements-matrix.md").read_text().splitlines()
                if line.startswith(f"| {req} |")
            ),
            "",
        )
        target = re.search(rf"\[{re.escape(spec)}\]\((specs/[\w-]+\.md)\)", row)
        if not target or f"`{test}`" not in row:
            raise ValueError(f"{key}: unresolved mapping {mapping}")
        contract = root / "docs" / target[1]
        require(contract.is_file(), f"{key}: missing specification {contract}")
        body = contract.read_text()
        require(
            key in body and req in body and body.startswith(f"# {spec} "),
            f"{key}: missing specification text in {contract}",
        )
    require(set(review["surface"]) == set(changes), "unreviewed surface inventory mismatch")
    require(review["digest"] == digest, f"stale review: candidate {digest}")
    require(
        review.get("owner") and review.get("environment") and review.get("evidence"),
        "missing review provenance",
    )
    if "harmless" in review:
        note = review["harmless"].strip()
        require(
            len(note) > 20
            and not changes
            and paths
            and all(name.endswith(".md") and name in note and (root / name).is_file() for name in paths),
            "unsupported no-change claim: cite every edited Markdown file and explain the check",
        )
    else:
        for area in AREAS:
            reason = review["areas"].get(area, "")
            require(
                len(reason) > 20 and re.search(r"\S+/\S+|`.+`", reason),
                f"{area}: supply an update or evidence-backed reason",
            )


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", required=True)
    ap.add_argument("--candidate-policy", type=Path, choices=[FIXTURE])
    ap.add_argument("--review", type=Path, default=REVIEW)
    ap.add_argument("--inventory", action="store_true")
    args = ap.parse_args()
    base = git(ROOT, "rev-parse", "--verify", args.base + "^{commit}").decode().strip()
    digest = candidate_digest(ROOT, base, policy(ROOT, args.candidate_policy))
    changes = public_delta(ROOT, base)
    print(
        json.dumps(
            {
                "base": base,
                "digest": digest,
                "surface": sorted(changes),
                "policy": "candidate" if args.candidate_policy else "active",
            },
            sort_keys=True,
        ),
        flush=True,
    )
    if args.inventory:
        return
    review = json.loads((ROOT / args.review).read_text())
    print("ADRs", decisions(ROOT))
    fragments(ROOT)
    examples(ROOT)
    reader(ROOT, review)
    subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-rs", "tests/test_coverage.py"], cwd=ROOT, check=True
    )
    review_impact(ROOT, review, changes, digest, checked_paths(ROOT, base))
    print("Reviewed contract checks passed")


if __name__ == "__main__":
    if sys.argv[1:2] == ["--parser"]:
        parser_inventory(Path(sys.argv[2]))
    else:
        try:
            main()
        except (
            ValueError,
            KeyError,
            IndexError,
            OSError,
            subprocess.CalledProcessError,
            ET.ParseError,
        ) as exc:
            sys.exit(f"contract check failed: {exc}")
