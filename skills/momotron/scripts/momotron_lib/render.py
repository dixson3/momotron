"""Self-contained plan HTML with native Mermaid and BPMN diagrams (REQ-MOMO-009).

Everything is inline (CSS, JS, SVG, JSON data); the page makes no network requests. Text is
HTML-escaped; JSON blocks escape ``<``, ``>``, ``&`` and line separators so no embedded value
can close a ``<script>`` element. Rendering reads YAML and the ledger only — it never runs a
project or process script.
"""

from __future__ import annotations

import hashlib
import html
import json
import re
from pathlib import Path
from urllib.parse import quote

from . import diagram_sources, diagrams, skill_root
from . import graph as gmod
from .bundle import Bundle
from .errors import MomoError
from .ledger import atomic_write, now

COMMENTS_ID = "momotron-comments"
COMMENTS_RE = re.compile(r'<script type="application/json" id="momotron-comments">(.*?)</script>', re.S)
KIND_LABEL = {
    "start": "Start",
    "end": "End",
    "task": "Task",
    "gateway": "Exclusive gateway",
    "gate": "Human gate",
}


def e(text) -> str:
    return html.escape("" if text is None else str(text), quote=True)


def json_block(data) -> str:
    """JSON safe inside a <script> element (REQ-MOMO-010.a)."""
    s = json.dumps(data, ensure_ascii=False, sort_keys=True)
    return (
        s.replace("&", "\\u0026")
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("\u2028", "\\u2028")
        .replace("\u2029", "\\u2029")
    )


def safe_href(rel: str) -> str | None:
    """Only bundle-relative links survive; anything with a scheme or traversal is dropped."""
    if not rel or ":" in rel.split("/")[0] or rel.startswith(("/", "\\")) or ".." in rel.split("/"):
        return None
    return quote(rel, safe="/._-~")


# ------------------------------------------------------------------- SVG


def render_svg(g: gmod.Graph, states: dict[str, dict], graph_id: str) -> str:
    projection = diagram_sources.bpmn(g)
    details = {
        n.id: {"title": n.title, "kind": KIND_LABEL[n.kind], "graph_kind": n.kind} for n in g.ordered()
    }
    raw = diagrams.render_many([projection])[0]
    return diagrams.interactive_svg(raw, projection, graph_id, details, states, g)


# ---------------------------------------------------------------- details


def _node_details(bundle: Bundle, n: gmod.Node, st: dict, closure: dict | None) -> dict:
    d = {
        "id": n.id,
        "kind": KIND_LABEL[n.kind],
        "graph_kind": n.kind,
        "title": n.title,
        "description": n.description,
        "state": st.get("state", "pending"),
        "selection": st.get("selection"),
        "outcomes": n.outcomes,
        "params": n.params,
        "checks": [" ".join(c["argv"]) for c in n.checks],
        "links": [],
    }
    if n.executor:
        ex = n.executor
        d["executor"] = (
            f"agent role {ex['role']}"
            if ex["kind"] == "agent"
            else f"runner-owned {ex['op']}"
            if ex["kind"] == "builtin"
            else "script " + " ".join(ex["argv"])
        )
    if n.candidate:
        d["candidate"] = "stages a candidate definition (validated on submit, published by the runner)"
    if st.get("gate"):
        d["gate"] = {k: st["gate"][k] for k in ("actor", "outcome", "evidence", "at")}
    links = []
    if n.description_asset:
        links.append(n.description_asset)
    if n.root != "processes":
        closure = bundle.closure(n.root)
    if n.process and closure and n.process in (closure.get("processes") or {}):
        for rel in sorted(closure["processes"][n.process]["files"]):
            links.append(f"{n.root}/{n.process}/{rel}")
    if n.executor and n.executor.get("kind") == "agent" and "/" not in n.executor["role"]:
        links.append(f"{n.root}/_roles/{n.executor['role']}.md")
    for rel in links:
        href = safe_href(rel)
        if href and (bundle.path / rel).exists():
            d["links"].append({"href": href, "text": rel})
    return d


def _current_states(state: dict) -> tuple[str | None, dict, str | None, dict]:
    product = state["runs"].get("product")
    reviews = [r for r in state["runs"].values() if r["kind"] == "review"]
    review = reviews[-1] if reviews else None
    return (
        "product" if product else None,
        product["nodes"] if product else {},
        review["id"] if review else None,
        review["nodes"] if review else {},
    )


def _planning_figures(bundle: Bundle, state: dict) -> list[tuple[str, gmod.Graph, dict, str | None, str]]:
    """Planning figures: the initial-round workflow and the revision-round workflow, each
    overlaid with its most recent run. Rounds are separate runs, so no back-edge is drawn."""
    pl = state.get("planning")
    if not pl or bundle.workflow_closure() is None:
        return []
    out = []
    for key, pid, prefix, kind in (
        ("planning", pl["planning_process"], "planning/", "planning"),
        ("revision", pl["revision_process"], "revision/", "revision"),
    ):
        try:
            g = gmod.build_planning_graph(bundle, pid, prefix, pl.get("params"))
        except MomoError:
            continue
        rounds = [r for r in pl["rounds"] if r["kind"] == kind]
        run = state["runs"].get(rounds[-1]["run"]) if rounds else None
        note = (
            f"Planning workflow <code>{e(pid)}</code> (round 1)"
            if kind == "planning"
            else f"Revision workflow <code>{e(pid)}</code> — each revision round is a separate run "
            f"({len(rounds)} so far, {e(pl['max_revision_rounds'] + pl.get('extensions', 0))} allowed)"
        )
        out.append((key, g, run["nodes"] if run else {}, run["id"] if run else None, note))
    return out


def _planning_section(state: dict) -> str:
    pl = state.get("planning")
    if not pl:
        return ""
    rows = "".join(
        f"<tr><td>{e(r['n'])}</td><td>{e(r['kind'])}</td><td>{e(r['run'])}</td>"
        f"<td>{e(r.get('candidate_revision'))}</td><td>{e(r.get('review_run') or '')}</td>"
        f"<td>{e(r.get('outcome') or 'in progress')}</td></tr>"
        for r in pl["rounds"]
    )
    cands = "".join(
        f"<li>revision {e(c['revision'])} · {e(c['source'])} · <code>{e(c['digest'][:12])}</code></li>"
        for c in pl["candidate_history"]
    )
    qs = "".join(
        f"<li><strong>{e(k)}</strong> ({e(v['status'])}) {e(v['text'])}"
        + (f" — <em>{e(v['answer']['text'])}</em> ({e(v['answer']['actor'])})" if v.get("answer") else "")
        + "</li>"
        for k, v in pl["questions"].items()
    )
    auth = pl.get("review_authorization")
    return (
        f'<section id="planning" aria-labelledby="planning-h"><h2 id="planning-h">Planning</h2>'
        f'<p>Status <strong class="planning-{e(pl["status"])}">{e(pl["status"])}</strong> · workflow digest '
        f"<code>{e(pl['workflow_digest'][:12])}</code> · review authorization: "
        f"{e(auth['actor']) if auth else 'none (a human starts each review)'}</p>"
        f"<table><thead><tr><th>Round</th><th>Kind</th><th>Run</th><th>Candidate revision</th>"
        f"<th>Review run</th><th>Outcome</th></tr></thead><tbody>{rows}</tbody></table>"
        f"<h3>Candidate revisions</h3><ul>{cands}</ul>"
        + (f"<h3>Questions</h3><ul>{qs}</ul>" if qs else "")
        + "</section>"
    )


# ------------------------------------------------------------- comments


def extract_comments(text: str) -> dict:
    m = COMMENTS_RE.search(text)
    if not m:
        return {"revision": 0, "comments": []}
    try:
        doc = json.loads(m.group(1))
    except json.JSONDecodeError as exc:
        raise MomoError("comments-invalid", "embedded comments block is not valid JSON") from exc
    if not isinstance(doc, dict) or not isinstance(doc.get("comments"), list):
        raise MomoError("comments-invalid", "embedded comments block is malformed")
    return doc


def replace_comments(text: str, doc: dict) -> str:
    block = f'<script type="application/json" id="{COMMENTS_ID}">{json_block(doc)}</script>'
    new, n = COMMENTS_RE.subn(lambda _m: block, text, count=1)
    if n != 1:
        raise MomoError("comments-invalid", "no comments block in the HTML file")
    return new


# ----------------------------------------------------------------- render


def _asset(name: str) -> str:
    return (skill_root() / "assets" / name).read_text(encoding="utf-8")


def render_html(bundle: Bundle, comments: dict | None = None) -> str:
    plan = bundle.plan()
    closure = bundle.closure()
    state = bundle.ledger().read()
    graphs = gmod.build_graph(bundle) if closure else {"product": gmod.build_product_graph(bundle)}
    prod_run, prod_states, rev_run, rev_states = _current_states(state)
    digest = bundle.definition_digest()
    approval = bundle.approval_state(state)
    comments = comments or {"revision": 0, "comments": []}
    details: dict[str, dict] = {
        "plan": {
            "id": "plan",
            "kind": "Plan",
            "title": plan["title"],
            "description": plan["objective"],
            "links": [],
        }
    }
    figures = []
    planned = _planning_figures(bundle, state)
    views = [
        *planned,
        ("review", graphs.get("review"), rev_states, rev_run, ""),
        ("product", graphs["product"], prod_states, prod_run, ""),
    ]
    views = [view for view in views if view[1] is not None]
    projections = {"overview": diagram_sources.overview(plan)}
    for key, g, states, _run_id, _note in views:
        graphs[key] = g
        for n in g.ordered():
            details[n.id] = _node_details(bundle, n, states.get(n.id, {}), closure)
        if g.nodes:
            projections[key] = diagram_sources.bpmn(g)
    overview_states = {}
    for step in plan["steps"]:
        sid = step["id"]
        if step["type"] == "process":
            children = [v["state"] for k, v in prod_states.items() if k.startswith(sid + "/")]
            state_name = "pending"
            if children and all(s == "skipped" for s in children):
                state_name = "skipped"
            elif children and all(s in ("succeeded", "skipped") for s in children):
                state_name = "succeeded"
            else:
                state_name = next(
                    (
                        s
                        for s in ("failed", "blocked", "running", "awaiting-decision", "cancelled")
                        if s in children
                    ),
                    "pending",
                )
            overview_states[sid] = {"state": state_name}
            details[sid] = {
                "id": sid,
                "title": step["title"],
                "kind": "Process",
                "graph_kind": "task",
                "state": state_name,
                "description": step.get("description", ""),
                "params": step.get("params", {}),
                "links": [],
            }
        else:
            overview_states[sid] = prod_states.get(sid, {})
    rendered = dict(zip(projections, diagrams.render_many(list(projections.values())), strict=True))
    overview_svg = diagrams.interactive_svg(
        rendered["overview"], projections["overview"], "overview", details, overview_states
    )
    figures.append(
        '<figure class="graph" id="graph-overview"><figcaption>Plan dependencies — Mermaid '
        '<button type="button" data-diagram-source="overview">Download Mermaid</button></figcaption>'
        f'<div class="scroll">{overview_svg}</div></figure>'
    )
    for key, g, states, run_id, note in views:
        caption = (note or f"{key.title()} graph") + (f" — run {e(run_id)}" if run_id else " — not started")
        svg = (
            diagrams.interactive_svg(rendered[key], projections[key], key, details, states, g)
            if key in projections
            else "<p>No executable nodes yet.</p>"
        )
        download = (
            f' <button type="button" data-diagram-source="{e(key)}">Download BPMN</button>'
            if key in projections
            else ""
        )
        figures.append(
            f'<figure class="graph" id="graph-{key}"><figcaption>{caption}{download}</figcaption>'
            f'<div class="scroll">{svg}</div></figure>'
        )
    node_ids = set(details)
    for c in comments["comments"]:
        c["orphaned"] = c.get("target") not in node_ids

    epics = {ep["id"]: ep["title"] for ep in plan.get("epics", [])}
    rows = "".join(
        f'<tr><td><a href="#node-{e(s["id"])}" data-node-link="{e(s["id"])}">{e(s["id"])}</a></td>'
        f"<td>{e(s['title'])}</td><td>{e(s['type'])}</td><td>{e(epics.get(s.get('epic'), ''))}</td>"
        f"<td>{e(', '.join(s.get('depends_on', [])))}</td></tr>"
        for s in plan["steps"]
    )
    criteria = "".join(
        f"<li><strong>{e(c['id'])}</strong> {e(c['text'])} "
        f'<span class="muted">({e(", ".join(c.get("verified_by", [])))})</span></li>'
        for c in plan.get("criteria", [])
    )
    scope = plan.get("scope") or {}
    scope_html = "".join(
        f"<h3>{e(k.title())}</h3><ul>{''.join(f'<li>{e(x)}</li>' for x in v)}</ul>"
        for k, v in scope.items()
        if v
    )
    appr = approval["state"]
    appr_text = {
        "none": "not approved",
        "stale": "approval stale (definition changed)",
        "current": f"approved by {approval.get('approval', {}).get('actor', '?')}",
    }[appr]
    data = {
        "plan_id": plan["id"],
        "digest": digest,
        "nodes": details,
        "graphs": {k: g.to_json() for k, g in graphs.items() if g is not None},
        "diagram_sources": {key: {"kind": p.kind, "source": p.source} for key, p in projections.items()},
    }
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="generator" content="momotron">
<title>{e(plan["title"])} — momotron plan</title>
<style>{_asset("render.css")}</style>
</head>
<body data-plan-id="{e(plan["id"])}" data-digest="{e(digest)}">
<header>
<h1>{e(plan["title"])}</h1>
<p class="objective">{e(plan["objective"])}</p>
<p class="meta">Plan <code>{e(plan["id"])}</code> · digest <code>{e(digest[:16])}</code> ·
<span class="approval approval-{e(appr)}">{e(appr_text)}</span> · rendered {e(now())}</p>
<p id="save-mode" class="notice" role="status">Opened as a file: this page is a read-only review artifact.
Saving comments requires <code>momotron serve {e(plan["id"])}</code>.</p>
</header>
<main>
<section id="summary" aria-labelledby="summary-h">
<h2 id="summary-h">Plan</h2>
<p>{e(plan.get("motivation", ""))}</p>
{scope_html}
<table><thead><tr><th>Step</th><th>Title</th><th>Type</th><th>Epic</th><th>Depends on</th></tr></thead>
<tbody>{rows}</tbody></table>
<h3>Success criteria</h3><ul>{criteria}</ul>
</section>
{_planning_section(state)}
<section id="graphs" aria-label="Process graphs"><p class="muted">Mermaid shows plan dependencies; BPMN shows expanded processes. These are read-only projections: execution readiness and selected-path joins follow Momotron's graph and ledger, not a BPMN engine.</p>{"".join(figures)}</section>
<aside id="details" aria-live="polite" aria-labelledby="details-h">
<h2 id="details-h">Details</h2>
<div id="details-body"><p class="muted">Select a node (click, or focus and press Enter) to see its details.</p></div>
<section id="comments" aria-labelledby="comments-h">
<h3 id="comments-h">Comments</h3>
<ul id="comment-list"></ul>
<form id="comment-form" hidden>
<label for="comment-author">Author</label><input id="comment-author" name="author" required maxlength="80">
<label for="comment-text">Comment on <span id="comment-target">plan</span></label>
<textarea id="comment-text" name="text" rows="4" required maxlength="8000"></textarea>
<button type="submit" id="comment-save">Save</button>
<p id="comment-status" role="status"></p>
</form>
</section>
<section id="orphans" aria-labelledby="orphans-h" hidden><h3 id="orphans-h">Orphaned comments</h3><ul id="orphan-list"></ul></section>
</aside>
</main>
<script type="application/json" id="momotron-graph">{json_block(data)}</script>
<script type="application/json" id="{COMMENTS_ID}">{json_block(comments)}</script>
<script>{_asset("render.js")}</script>
</body>
</html>
"""


def render(bundle: Bundle, out: Path | None = None) -> dict:
    target = out or bundle.path / "plan.html"
    comments = None
    if target.is_file():
        comments = extract_comments(target.read_text(encoding="utf-8"))
        comments["comments"] = [{k: v for k, v in c.items() if k != "orphaned"} for c in comments["comments"]]
    text = render_html(bundle, comments)
    atomic_write(target, text.encode("utf-8"))
    if target == bundle.path / "plan.html":
        bundle.write_index()
    doc = extract_comments(text)
    return {
        "html": str(target),
        "sha256": hashlib.sha256(text.encode()).hexdigest(),
        "comments": len(doc["comments"]),
        "orphaned": sum(1 for c in doc["comments"] if c.get("orphaned")),
    }
