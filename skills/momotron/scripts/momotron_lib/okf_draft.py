# Copyright (c) 2026 James Dixson (dixson3). MIT License.
"""Narrow, deterministic Markdown edits over a verified in-memory bundle."""

import json
import re
from datetime import UTC, datetime
from pathlib import PurePosixPath
from urllib.parse import urlsplit

from .okf_sync import canonical, digest, path_parts, require, required

ACTOR = "momotron/okf-sync-v1"
MARKER = "<!-- momotron:definition -->"
END = "<!-- /momotron:definition -->"
LABEL = re.compile(r"\[\^([A-Za-z0-9_-]+)\]")
LINK = re.compile(r"\[([^\[\]\n]+)\]\(([^()\s]+)\)")
FRONT = re.compile(r"\A---\r?\n(.*?)^---(?:\r?\n|\Z)", re.S | re.M)


def _front(raw: bytes) -> re.Match[str]:
    text = raw.decode("utf-8")
    m = required(FRONT.match(text))
    require("\x00" not in text)
    return m


def split(raw):
    m = _front(raw)
    return m[1], m.string[m.end() :], m.start(1), m.end(1)


def instant(value):
    require(
        isinstance(value, str)
        and re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d\d:\d\d:\d\d(?:\.\d{1,6})?(?:Z|[+-]\d\d:\d\d)", value)
    )
    require(not value.endswith("-00:00"))
    if not value.endswith("Z"):
        require(int(value[-5:-3]) < 24 and int(value[-2:]) < 60)
    return datetime.fromisoformat(value).astimezone(UTC)


def stamp(meta, now):
    current = instant(now)
    require(now.endswith(("Z", "+00:00")))
    prior = []
    if "generated" in meta:
        generated = meta["generated"]
        require(isinstance(generated, dict) and isinstance(generated["by"], str) and generated["by"].strip())
        prior.append(instant(generated["at"]))
    verified = meta.get("verified", [])
    if isinstance(verified, dict):
        verified = [verified]
    require(isinstance(verified, list))
    for event in verified:
        require(isinstance(event, dict) and isinstance(event.get("by"), str) and event["by"].strip())
        prior.append(instant(event["at"]))
    require(all(current > old for old in prior))
    return {"by": ACTOR, "at": current.isoformat().replace("+00:00", "Z")}


def line(value):
    require(isinstance(value, str) and value.strip() and all(c.isprintable() for c in value))
    require(not re.search(r"(^[>#-]|^\* |^\d+\. |\[\^|!\[|`|<|\\|\{\{|\|\||\x00)", value))
    return value.strip()


def meaning(content):
    # Remove just the address of a plain inline link; retain punctuation and word boundaries.
    plain = LINK.sub(r"\1", content)
    # Only remove paired emphasis at word boundaries; arithmetic, identifiers and negation matter.
    for delimiter in ("**", "__", "*", "_"):
        symbol = re.escape(delimiter)
        plain = re.sub(
            r"(?<![\w_*])" + symbol + r"(\w+(?:[ \t]+\w+)*)" + symbol + r"(?![\w_*])", r"\1", plain
        )
    require(not re.search(r"[\[\]<>`\\]|!\[|\{\{", plain))
    require(not re.search(r"(?:!\[|\[\^|(?m:^[ \t]*#{1,6} ))", content))
    return " ".join(plain.split())


def definition(body, edit):
    """Locate one owned paragraph. An ambiguous human section is never a merge target."""
    if MARKER in body or END in body:
        require(re.search(r"(?m)^" + re.escape(MARKER) + r"\r?$", body))
        require(re.search(r"(?m)^" + re.escape(END) + r"\r?$", body))
        require(body.count(MARKER) == body.count(END) == 1)
        start = body.index(MARKER) + len(MARKER)
        stop = body.index(END, start)
    else:
        sections = list(re.finditer(r"^## Definition[ \t]*\r?$", body, re.M))
        require(len(sections) == 1)
        start = sections[0].end()
        rest = re.search(r"^(?:#{1,6} |\[\^[^\]]+\]:)", body[start:], re.M)
        stop = start + rest.start() if rest else len(body)
    require(not re.search(r"(?m)^\s*(?:~~~|```|<!--)", body[:start].replace(MARKER, "")))
    segment = body[start:stop]
    old = segment.strip()
    require(not re.search(r"(?m)^ {4}|^\t|<!--|-->|~~~|```", segment))
    require(old and not re.search(r"\r?\n\s*\r?\n|(?m:^[ \t]*(?:[-+*#>]|\d+[.)] ))", old))
    require(
        edit
        in ("revise", "update", "definition", "formatting", "retire", old, "sha256:" + digest(old.encode()))
        or edit.startswith("superseded_by: ")
    )
    start += len(segment) - len(segment.lstrip())
    return start, start + len(old), old


def quote(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False)


def patch_metadata(raw, parsed, updates, additions):
    """Replace only owned scalar spans. Keep comments, order and unknown children byte-for-byte."""
    fields = parsed["spans"]
    newline = "\r\n" if "\r\n" in raw else "\n"
    patches = []
    extra = []
    for key, value in updates.items():
        node = fields.get(key)
        if node is None:
            extra.append(f"{key}: {quote(value)}")
        elif key == "generated":
            for sub, val in value.items():
                if sub not in ("by", "at"):
                    continue
                span = node["fields"][sub]
                require(not ("fields" in span or "items" in span))
                patches.append((span["start"], span["end"], quote(val)))
        else:
            require("fields" not in node and "items" not in node)
            patches.append((node["start"], node["end"], quote(value)))
    if additions:
        if "sources" not in fields:
            extra.append("sources: " + quote(additions))
        else:
            node = fields["sources"]
            require("items" in node)
            if node["flow"]:
                pos = node["end"] - 1
                require(raw[pos] == "]")
                patches.append((pos, pos, (", " if node["items"] else "") + ", ".join(map(quote, additions))))
            else:
                pos = node["start"]
                indent = " " * (pos - raw.rfind("\n", 0, pos) - 1)
                require(raw[pos] == "-" and raw[raw.rfind("\n", 0, pos) + 1 : pos] == indent)
                patches.append((pos, pos, "".join("- " + quote(v) + newline + indent for v in additions)))
    for a, b, data in sorted(patches, reverse=True):
        raw = raw[:a] + data + raw[b:]
    require(raw.endswith("\n"))
    return raw + "".join(k + newline for k in extra)


def citation(source):
    title = line(source["title"])
    resource = line(source["resource"])
    require(not re.search(r"[\[\]\s<>]", resource))
    require(
        not urlsplit(resource).scheme
        or urlsplit(resource).scheme.lower() not in ("javascript", "data", "file")
    )
    return dict(id=source["id"], title=title, resource=resource)


def definitions(body):
    rows = re.findall(r"^\[\^([^\]\n]+)\]:[ \t]*(.*?)\r?$", body, re.M)
    require(len({i.casefold() for i, _ in rows}) == len(rows))
    return dict(rows)


def cite(body, meta, refs):
    known = meta.get("sources", [])
    require(isinstance(known, list))
    by_id = {str(s["id"]).casefold(): s for s in known}
    require(len(by_id) == len(known))
    notes = definitions(body)
    additions = []
    footer = []
    for ref in refs:
        key = ref["id"]
        prior = by_id.get(key.casefold())
        if prior is None:
            require(key.casefold() not in {n.casefold() for n in notes})
            additions.append(ref)
        else:
            require(all(prior.get(k) == v for k, v in ref.items()))
        if key in notes:
            require(notes[key] in (ref["title"], ref["title"] + " (" + ref["resource"] + ")"))
        else:
            footer.append(f"[^{key}]: {ref['title']}")
    if footer:
        nl = "\r\n" if "\r\n" in body else "\n"
        body += nl * 2 + nl.join(footer) + nl
    return body, additions


def render(path, base, parsed, target, edit, refs, now, change_id):
    new = base is None
    claim = line(edit["claim"])
    intent = edit["intent"]
    require(edit["base_sha256"] == (None if new else digest(base)))
    meta = {} if new else parsed["values"]
    require((intent == "create") == new)
    require(
        new or meta.get("type") and meta.get("type") != "Attested Computation" and not meta.get("computation")
    )
    require(meta.get("status") in (None, "draft", "stable"))
    if target in ("retire", "formatting", "create"):
        require(intent == target)
    require(not target.startswith("superseded_by: ") or intent == "retire")
    notes = "".join("[^" + ref["id"] + "]" for ref in refs)
    require(notes)
    fields = {}
    if new:
        require(target in ("create", "add", "revise", "new", claim) or target.startswith("create: "))
        title = PurePosixPath(path).stem.replace("-", " ").replace("_", " ").capitalize()
        if target.startswith("create: "):
            title = line(target.removeprefix("create: "))
        require(title and len(claim) <= 512)
        fields.update(type="Concept", title=title, description=claim)
        body = f"# {title}\n\n## Definition\n\n{MARKER}\n{claim}{notes}\n{END}\n"
        front = None
        semantic = True
    else:
        front = _front(base)
        body = front.string[front.end() :]
        if intent == "retire":
            require("x-momotron-retirement" not in meta and "superseded_by" not in meta)
            require(not re.search(r"(?im)^## Retirement\s*$", body))
            fields["x-momotron-retirement"] = claim
            if target.startswith("superseded_by: "):
                replacement = target.split(": ", 1)[1]
                path_parts(replacement)
                require(replacement != path and replacement.endswith(".md"))
                fields["superseded_by"] = "/" + replacement
            body += f"\n\n## Retirement\n\n{claim}{notes}\n"
            semantic = True
        else:
            a, b, old = definition(body, target)
            suffix = re.search(r"(?:\[\^[A-Za-z0-9_-]+\])+$", old)
            plain = old[: suffix.start()] if suffix else old
            semantic = meaning(plain) != meaning(claim)
            if not semantic:
                require(suffix and suffix[0] == notes)
            require(intent != "formatting" or not semantic)
            body = body[:a] + claim + notes + body[b:]
    body, additions = cite(body, meta, refs)
    if semantic:
        generated = stamp(meta, now)
        generated = {**meta.get("generated", {}), **generated}
        fields.update(generated=generated, status="deprecated" if intent == "retire" else "draft")
        fields["x-momotron-change-id"] = change_id
    else:
        require(not additions)
        require(meta.get("generated") is not None)
        stamp(meta, "9999-12-31T23:59:59.999999Z")
    after = {**meta, **fields}
    if additions:
        after["sources"] = additions + meta.get("sources", [])
    if front is None:
        yaml = "".join(f"{k}: {quote(v)}\n" for k, v in after.items())
        result = "---\n" + yaml + "---\n" + body
    else:
        yaml = patch_metadata(front[1], parsed, fields, additions)
        text = front.string
        result = text[: front.start(1)] + yaml + text[front.end(1) : front.end()] + body
    require(result.encode() != base)
    return result.encode(), after, semantic


def plan_paths(edits):
    names = {"log.md"}
    seen = set()
    for item in edits:
        name = item["path"]
        path_parts(name)
        path = PurePosixPath(name)
        require(path.suffix == ".md" and path.name.casefold() not in ("index.md", "log.md"))
        require(name.casefold() not in seen)
        seen.add(name.casefold())
        names.add(name)
        names.update((p / "index.md").as_posix() for p in path.parents)
    require(edits and len(names) <= 128 and len({p.casefold() for p in names}) == len(names))
    return sorted(names)


def index_document(name, raw, rows):
    if name == "index.md":
        if raw is None or not raw.startswith(b"---"):
            body_bytes = b"# Index\n" if raw is None else raw
            raw = (
                b'---\nokf_version: "0.3"\ntitle: "Concept index"\ndescription: "Use this index to locate the concepts in this bundle."\n---\n'
                + body_bytes
            )
        front = _front(raw)
        prefix, body = front.string[: front.end()], front.string[front.end() :]
    else:
        prefix = ""
        body = raw.decode() if raw is not None else "# Index\n"
        require(not body.startswith("---"))
    nl = "\r\n" if "\r\n" in body else "\n"
    for path, meta in sorted(rows.items()):
        rel = PurePosixPath(path).relative_to(PurePosixPath(name).parent).as_posix()
        label = line(meta["title"])
        description = line(meta["description"])
        require(not re.search(r"[\[\]()]", label))
        entry = f"* [{label}]({rel}) - {description}"
        occurrences = list(
            re.finditer(r"(?m)^[*-] \[[^\]\r\n]+\]\((?:\./)?" + re.escape(rel) + r"\)[^\r\n]*", body)
        )
        require(len(occurrences) <= 1)
        if occurrences:
            match = occurrences[0]
            require(re.search(r"(?m)^## ", body[: match.start()]))
            body = body[: match.start()] + entry + body[match.end() :]
        else:
            require("](" + rel + ")" not in body and "](./" + rel + ")" not in body)
            group = "## " + line(meta["type"])
            pos = [h.end() for h in re.finditer("(?m)^" + re.escape(group) + r"\r?\n", body)]
            require(len(pos) <= 1)
            if pos:
                body = body[: pos[0]] + entry + nl + body[pos[0] :]
            else:
                body += nl + group + nl + nl + entry + nl
    return (prefix + body).encode()


def history(data, date, change_id, items):
    text = data.decode()
    require(not text.startswith("---"))
    nl = "\r\n" if "\r\n" in text else "\n"
    marker = f"<!-- x-momotron-change-id: {change_id} "
    items = sorted(items)
    require(items and len(items) == len(set(items)))
    require(all(re.fullmatch(r"[a-zA-Z0-9._/-]+ [a-f0-9]{64}", item) for item in items))
    event = (
        "* "
        + ", ".join(f"[{p.split()[0]}]({p.split()[0]})" for p in items)
        + " "
        + marker
        + digest(canonical(items))
        + " -->"
    )
    rows = list(re.finditer(r"^## ([0-9]{4}-[0-9]{2}-[0-9]{2})\r?$", text, re.M))
    dates = [datetime.strptime(m[1], "%Y-%m-%d").date().isoformat() for m in rows]
    require(dates == sorted(set(dates), reverse=True) and len(rows) == len(re.findall("^## ", text, re.M)))
    if marker in text:
        require(text.count(marker) == 1 and event in text.splitlines())
        require(
            [d for d, m in zip(dates, rows, strict=True) if m.start() < text.index(marker)][-1:] == [date]
        )
        return data
    if date in dates:
        pos = rows[dates.index(date)].end() + 1
        return (text[:pos] + ("" if text[:pos].endswith("\n") else nl) + event + nl + text[pos:]).encode()
    pos = next((m.start() for m in rows if m[1] < date), len(text))
    return (text[:pos] + (nl if pos else "") + f"## {date}" + nl + nl + event + nl + nl + text[pos:]).encode()
