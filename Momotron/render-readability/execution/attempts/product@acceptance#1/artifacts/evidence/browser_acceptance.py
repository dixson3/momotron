"""Independent real-browser acceptance over rendered Momotron HTML (read-only on bundles).

Usage: uv run python browser_acceptance.py <out-dir> <name>=<html> [<name>=<html> ...]
Writes <out-dir>/browser-<name>.json and screenshots under <out-dir>/screenshots/.
Every non-file request is aborted and recorded (offline check).
"""

import json
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

from playwright.sync_api import sync_playwright

MEASURE = r"""
() => {
  const own = (v, sel) => [...v.querySelectorAll(sel)].filter(x => x.closest('[data-view]') === v);
  const box = r => ({x: r.x, y: r.y, w: r.width, h: r.height});
  const inter = (a, b) => Math.max(0, Math.min(a.right, b.right) - Math.max(a.left, b.left)) *
                          Math.max(0, Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top));
  const out = {iw: innerWidth, sw: document.documentElement.scrollWidth, views: []};
  document.querySelectorAll('[data-view]').forEach(v => {
    const svg = own(v, 'svg')[0];
    if (!svg) { out.views.push({view: v.dataset.view, svg: false}); return; }
    const r = svg.getBoundingClientRect();
    const vb = svg.viewBox && svg.viewBox.baseVal && svg.viewBox.baseVal.width ? svg.viewBox.baseVal : null;
    const scale = vb ? r.width / vb.width : 1;
    let minFont = 1e9;
    svg.querySelectorAll('text').forEach(t => {
      if (!t.textContent.trim()) return;
      const fs = parseFloat(getComputedStyle(t).fontSize);
      const ctm = t.getScreenCTM();
      const s = ctm ? Math.hypot(ctm.a, ctm.b) : scale;
      minFont = Math.min(minFont, fs * s);
    });
    // Labels (flow names, external event labels) vs node shapes.
    const shapes = [...svg.querySelectorAll('g.djs-shape')].filter(g => !(g.dataset.elementId || '').endsWith('_label'));
    const labels = [...svg.querySelectorAll('g.djs-shape')].filter(g => (g.dataset.elementId || '').endsWith('_label'));
    const overlaps = [];
    labels.forEach(l => {
      const lt = l.querySelector('text'); if (!lt || !lt.textContent.trim()) return;
      const lr = lt.getBoundingClientRect();
      shapes.forEach(s => {
        const vis = s.querySelector('.djs-visual'); if (!vis) return;
        const sr = vis.getBoundingClientRect();
        const a = inter(lr, sr);
        if (a > 4) overlaps.push({label: lt.textContent.trim(), shape: s.dataset.elementId, area: Math.round(a)});
      });
      // Labels overlapping other labels.
    });
    for (let i = 0; i < labels.length; i++) for (let j = i + 1; j < labels.length; j++) {
      const a = labels[i].querySelector('text'), b = labels[j].querySelector('text');
      if (!a || !b || !a.textContent.trim() || !b.textContent.trim()) continue;
      const ar = inter(a.getBoundingClientRect(), b.getBoundingClientRect());
      if (ar > 4) overlaps.push({label: a.textContent.trim(), label2: b.textContent.trim(), area: Math.round(ar)});
    }
    // Click interception: centre of each visible clickable node must hit that node.
    const blocked = [];
    own(v, '[data-node-id][role=button], [data-view-link]').forEach(n => {
      const rr = n.getBoundingClientRect(); if (!rr.width) return;
      const cx = rr.x + rr.width / 2, cy = rr.y + rr.height / 2;
      if (cy < 0 || cy > innerHeight || cx < 0 || cx > innerWidth) return;  // off-screen: skipped
      const hit = document.elementFromPoint(cx, cy);
      if (!hit || !n.contains(hit)) blocked.push({node: n.dataset.nodeId || n.dataset.viewLink, hit: hit && (hit.closest('g') || hit).outerHTML.slice(0, 120)});
    });
    const texts = [...svg.querySelectorAll('text')].map(t => t.textContent.trim()).filter(Boolean);
    const container = svg.parentElement;
    out.views.push({view: v.dataset.view, key: v.dataset.viewKey, open: v.tagName !== 'DETAILS' || v.open,
      rendered: box(r), viewBox: vb ? {w: vb.width, h: vb.height} : null, scale: +scale.toFixed(3),
      minFontPx: minFont === 1e9 ? null : +minFont.toFixed(2), overlaps, clickBlocked: blocked,
      localScroll: container.scrollWidth > container.clientWidth + 1, texts,
      synthetic: own(v, '[data-synthetic]').map(s => s.dataset.synthetic),
      syntheticClickable: own(v, '[data-synthetic]').filter(s => s.dataset.synthetic !== 'subprocess' && getComputedStyle(s).pointerEvents !== 'none' && (s.getAttribute('role') === 'button' || s.hasAttribute('data-node-id'))).length,
      activeFlows: own(v, '.edge-active, .flow-synthetic.edge-active').length,
      inactiveFlows: own(v, '.edge-inactive').length,
      states: own(v, '[data-node-id]').map(n => [n.dataset.nodeId, (n.getAttribute('class') || '').split(' ').find(c => c.startsWith('state-'))])});
  });
  return out;
}
"""


def launch(pw):
    for kw in ({}, {"channel": "chrome"}):
        try:
            return pw.chromium.launch(headless=True, **kw)
        except Exception:  # noqa: BLE001
            continue
    raise SystemExit("no browser")


def guarded(ctx, log):
    def route(r):
        url = r.request.url
        if url.startswith(("file:", "data:", "blob:", "about:")):
            r.continue_()
        else:
            log.append(url)
            r.abort()

    ctx.route("**/*", route)


def run(out: Path, name: str, html: Path, br) -> dict:
    shots = out / "screenshots"
    shots.mkdir(parents=True, exist_ok=True)
    res: dict = {"name": name, "html": html.name, "external_requests": [], "console_errors": []}
    url = html.resolve().as_uri()
    for label, vp in (("1440", {"width": 1440, "height": 1000}), ("390", {"width": 390, "height": 844})):
        ctx = br.new_context(viewport=vp, accept_downloads=True)
        guarded(ctx, res["external_requests"])
        page = ctx.new_page()
        page.on("console", lambda m: m.type == "error" and res["console_errors"].append(m.text))
        page.on("pageerror", lambda e: res["console_errors"].append(str(e)))
        page.goto(url)
        page.wait_for_load_state("load")
        res[f"default_open_{label}"] = page.evaluate(
            "() => [...document.querySelectorAll('details.view')].map(d => [d.dataset.view, d.open])"
        )
        res[f"section_order_{label}"] = page.evaluate(
            "() => [...document.querySelectorAll('h2')].map(h => h.textContent.trim())"
        )
        page.screenshot(path=str(shots / f"{name}-{label}-default.png"), full_page=True)
        page.evaluate("() => document.querySelectorAll('details').forEach(d => d.open = true)")
        page.wait_for_timeout(300)
        res[f"metrics_{label}"] = page.evaluate(MEASURE)
        page.screenshot(path=str(shots / f"{name}-{label}-all-open.png"), full_page=True)
        if label == "1440":
            for v in page.query_selector_all("[data-view]"):
                slug = v.get_attribute("data-view")
                v.scroll_into_view_if_needed()
                v.screenshot(path=str(shots / f"{name}-1440-view-{slug}.png"))
        ctx.close()

    # Interactions at 1440 on a fresh page (panels collapsed as delivered).
    ctx = br.new_context(viewport={"width": 1440, "height": 1000}, accept_downloads=True)
    guarded(ctx, res["external_requests"])
    page = ctx.new_page()
    page.goto(url)
    inter: dict = {}
    first_child = page.query_selector("details.view")
    if first_child:
        slug = first_child.get_attribute("data-view")
        link = page.query_selector(f'[data-synthetic="subprocess"][data-view-link="{slug}"]')
        # Keyboard: focus the collapsed subprocess shape and press Enter.
        link.focus()
        page.keyboard.press("Enter")
        page.wait_for_timeout(200)
        inter["keyboard_enter_opens"] = page.evaluate(f"() => document.getElementById('view-{slug}').open")
        inter["focus_after_open"] = page.evaluate(
            "() => document.activeElement && (document.activeElement.id || document.activeElement.tagName)"
        )
        page.evaluate(f"() => document.getElementById('view-{slug}').open = false")
        link.focus()
        page.keyboard.press("Space")
        page.wait_for_timeout(200)
        inter["keyboard_space_opens"] = page.evaluate(f"() => document.getElementById('view-{slug}').open")
        # Mouse: collapse, then click the shape.
        page.evaluate(f"() => document.getElementById('view-{slug}').open = false")
        link.click()
        page.wait_for_timeout(200)
        inter["click_opens"] = page.evaluate(f"() => document.getElementById('view-{slug}').open")
        # A deepest canonical node inside collapsed panels: select via the Views nav / hash path.
        page.evaluate("() => document.querySelectorAll('details.view').forEach(d => d.open = false)")
        deep = page.evaluate("""() => { let best=null, d=-1; document.querySelectorAll('[id^="node-"][data-node-id][role=button]').forEach(n => {
            const v = n.closest('[data-view]'); const k = +(v && v.dataset.depth || 0); if (k > d) {d = k; best = n.dataset.nodeId;} }); return best; }""")
        inter["deep_node"] = deep
        nav = page.query_selector(
            f'#view-nav a[href="#view-{page.evaluate("(id) => document.getElementById('node-' + id).closest('[data-view]').dataset.view", deep)}"]'
        )
        if nav:
            nav.click()
            page.wait_for_timeout(200)
            inter["nav_reveals_ancestors"] = page.evaluate(
                "(id) => { let ok = true; for (let p = document.getElementById('node-' + id); p; p = p.parentElement) if (p.tagName === 'DETAILS' && !p.open) ok = false; return ok; }",
                deep,
            )
        node = page.query_selector(f'[id="node-{deep}"]')
        node.click()
        inter["click_selects"] = page.text_content("#details-body")[:200]
        inter["comment_target_after_click"] = page.text_content("#comment-target")
        # Keyboard selection: Tab to the next canonical node and press Enter.
        node.focus()
        others = page.evaluate(
            "(id) => [...document.querySelectorAll('[id^=\"node-\"][data-node-id][role=button]')].filter(n => n.getBoundingClientRect().width).map(n => n.id).filter(x => x !== 'node-' + id)",
            deep,
        )
        if others:
            page.focus(f'[id="{others[0]}"]')
            page.keyboard.press("Space")
            inter["keyboard_selects"] = {
                "target": others[0],
                "comment_target": page.text_content("#comment-target"),
            }
        # Overview (Mermaid) node: keyboard selection of a process step.
        ov = page.query_selector('[id^="overview-node-"][role=button]')
        if ov:
            ov.focus()
            page.keyboard.press("Enter")
            inter["overview_keyboard_selects"] = {
                "target": ov.get_attribute("id"),
                "comment_target": page.text_content("#comment-target"),
            }
        # Synthetic helpers are not selectable.
        syn = page.query_selector('[data-synthetic="terminal"]')
        if syn:
            before = page.text_content("#comment-target")
            syn.scroll_into_view_if_needed()
            syn.click(force=True)
            inter["terminal_click_changes_target"] = page.text_content("#comment-target") != before
            inter["terminal_pointer_events"] = page.evaluate("(e) => getComputedStyle(e).pointerEvents", syn)
        # Native downloads: every view's BPMN plus the Mermaid overview.
        # A fresh page per button: Chrome throttles the 11th+ automatic download from one page.
        downloads = []
        keys = page.evaluate(
            "() => [...document.querySelectorAll('[data-diagram-source]')].map(b => b.dataset.diagramSource)"
        )
        for key in keys:
            dpage = ctx.new_page()
            dpage.goto(url)
            dpage.evaluate("() => document.querySelectorAll('details').forEach(d => d.open = true)")
            with dpage.expect_download() as dl:
                dpage.click(f'[data-diagram-source="{key}"]')
            d = dl.value
            p = out / "downloads" / name / d.suggested_filename
            p.parent.mkdir(parents=True, exist_ok=True)
            d.save_as(str(p))
            text = p.read_text()
            entry = {"key": key, "file": d.suggested_filename, "bytes": len(text)}
            if p.suffix == ".bpmn":
                root = ET.fromstring(text)
                proc = root.find("{http://www.omg.org/spec/BPMN/20100524/MODEL}process")
                entry["isExecutable"] = proc.get("isExecutable") if proc is not None else None
                entry["parses"] = True
            else:
                entry["first_line"] = text.splitlines()[0]
            downloads.append(entry)
            dpage.close()
        inter["downloads"] = downloads
    res["interactions"] = inter
    ctx.close()
    return res


def main():
    out = Path(sys.argv[1])
    out.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as pw:
        br = launch(pw)
        for arg in sys.argv[2:]:
            name, html = arg.split("=", 1)
            res = run(out, name, Path(html), br)
            (out / f"browser-{name}.json").write_text(json.dumps(res, indent=1))
            print(
                name,
                "external:",
                len(res["external_requests"]),
                "console errors:",
                len(res["console_errors"]),
            )
        br.close()


if __name__ == "__main__":
    main()
