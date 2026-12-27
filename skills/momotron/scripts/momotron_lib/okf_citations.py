"""Check research citations against the sealed official scan and original Markdown."""

import json
import re
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Never

from . import okf, okf_env, okf_pins, okf_protocol, okf_research
from .errors import MomoError


def reject(reason: str) -> Never:
    raise MomoError("okf-citation-invalid", reason)


def provenance(data, path):
    scan = data["reports"]["okf-scan"]
    member = next((m for m in scan["members"] if m["name"] == path and m["kind"] == "file"), None)
    if not member or not path.endswith(".md"):
        reject("Cite a verified Markdown concept")
    item = next((c for c in data["candidates"] if c["path"] == path), None)
    info: dict = dict(path=path, sha256=member["sha256"], evaluated_at=data["now"], caveats=[])
    if scan["verdict"] == "manual":
        info.update(
            status="unchecked",
            trust="unchecked",
            generated_at=None,
            freshness="unchecked",
            unchecked=["status", "trust", "generated_at", "freshness", "sources"],
            caveats=["manual"],
        )
        return info
    if not item:
        reject("Concept absent from approved scan")
    notes = info["caveats"]
    if not item["current"]:
        notes.append("noncurrent")
    if not item["generated_at"]:
        notes.append("unknown-generation")
    if item["verified_before_change"]:
        notes.append("verified-before-change")
    if item["trust"] == "unverified":
        notes.append("unverified")
    if item["stale"]:
        notes.append("stale")
        try:
            datetime.fromisoformat(item["stale_after"])
        except (TypeError, ValueError):
            notes.append("invalid-stale_after")
    info.update(
        status=item["status"],
        trust=item["trust"],
        generated_at=item["generated_at"],
        superseded_by=item["superseded_by"] if item["status"] == "deprecated" else None,
        freshness="stale" if item["stale"] else "fresh" if item["stale_after"] else "unknown",
    )
    if info["freshness"] == "unknown":
        notes.append("unknown-freshness")
    return info


def lineage(run, body):
    pins = okf_pins.verify(run.path, required=True)
    provider = okf_pins.provider(run.path, "consume")
    with TemporaryDirectory() as directory:
        base = Path(directory)
        (base / "scripts").mkdir()
        (base / "scripts/scan.py").write_bytes(provider.files["scripts/scan.py"])
        (base / "concept.md").write_bytes(body.encode())
        for name in ("okf_adapter.py", "okf_adapter.py.lock"):
            key = "adapter/" + name
            (base / name).write_bytes(okf._verified(run.inputs_dir, "okf/" + key, pins["files"][key]))
        result = okf_env.invoke(
            "scan",
            directory,
            ".",
            "unused",
            "lineage",
            script=base / "okf_adapter.py",
            capture=okf_protocol.capture,
            timeout=15,
        )
        if result.returncode:
            reject("Cannot verify source lineage")
        return json.loads(result.stdout)


def citation(run, data, path, concept):
    expected = provenance(data, path)
    labels = sorted(set(re.findall(r"\[\^([^\]\r\n]+)\](?!:)", concept["body"])))
    footnotes = []
    if labels and "unchecked" not in expected:
        rows = lineage(run, concept["body"])
        for label in labels:
            matches = [row for row in rows if str(row["id"]) == label and row["id"] is not None]
            if len(matches) == 1:
                row = matches[0]
                footnotes.append(dict(label=label, title=row["title"], resource=row["resource"]))
            else:
                expected["caveats"].append("unresolved-footnote:" + label)
    elif labels:
        expected["unchecked_labels"] = labels
    expected["footnotes"] = footnotes
    return expected


def validate(run, workspace, params, sources, prior=None):
    data = okf_research.verify(run, workspace, params)
    if not isinstance(sources, list) or not all(isinstance(s, dict) for s in sources):
        reject("Expected a list of source objects")
    if prior is not None and sources != prior:
        reject("Preserve the retrieved sources and their provenance")
    ids = set()
    for source in sources:
        if (
            type(source.get("id")) not in (int, str)
            or source["id"] in ids
            or not all(
                isinstance(source.get(key), str) and source[key].strip() for key in ("title", "locator")
            )
        ):
            reject("Sources require distinct ids, titles and locators")
        ids.add(source["id"])
        path = source["locator"]
        if "okf" not in source:
            external = re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*:", path)
            if external or not (path.endswith(".md") or path.startswith(params["okf"]["root"] + "/")):
                continue
        concept = okf_research.read_member(workspace, params, path)
        expected = citation(run, data, path, concept)
        if source.get("okf") != expected:
            reject("OKF source metadata differs from verified provenance")
