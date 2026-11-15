"""Persistent HTML comments through the loopback server (REQ-MOMO-010)."""
import http.client
import json
import os
import re
import stat
import threading

import pytest
import yaml
from helpers import make_bundle, make_project, plan_doc
from momotron_lib import bundle as bmod
from momotron_lib import config as cfgmod
from momotron_lib import render as rmod
from momotron_lib import serve as smod

pytestmark = pytest.mark.req("REQ-MOMO-010")
AGENT = {"kind": "agent", "role": "worker"}
HOSTILE = '</script><script>alert(1)</script> & <img src=x onerror=alert(2)>\n"quoted"\u2028line'


@pytest.fixture
def bundle(tmp_path, monkeypatch):
    proj = make_project(tmp_path, monkeypatch)
    plan = plan_doc(steps=[{"id": "s1", "title": "first", "type": "task", "executor": AGENT},
                           {"id": "s2", "title": "second", "type": "task", "executor": AGENT, "depends_on": ["s1"]}])
    b, cfg = make_bundle(proj, plan)
    bmod.freeze(b, cfg)
    rmod.render(b)
    return b


@pytest.fixture
def server(bundle):
    srv, _ = smod.start(bundle)
    yield srv
    srv.shutdown()
    srv.server_close()


def post(srv, body, token=None, origin="default", host=None, raw=None, ctype="application/json"):
    conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=10)
    data = raw if raw is not None else json.dumps(body).encode()
    headers = {"Content-Type": ctype, "Host": host or f"127.0.0.1:{srv.port}",
               "X-Momotron-Token": srv.token if token is None else token}
    if origin == "default":
        headers["Origin"] = f"http://127.0.0.1:{srv.port}"
    elif origin is not None:
        headers["Origin"] = origin
    conn.request("POST", "/api/comments", body=data, headers=headers)
    r = conn.getresponse()
    out = r.status, json.loads(r.read() or b"{}")
    conn.close()
    return out


def get(srv, path, host=None):
    conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=10)
    conn.request("GET", path, headers={"Host": host or f"127.0.0.1:{srv.port}"})
    r = conn.getresponse()
    out = r.status, r.read()
    conn.close()
    return out


def disk(bundle):
    return rmod.extract_comments((bundle.path / "plan.html").read_text())


def comment(cid, text="looks good", target="s1"):
    return {"id": cid, "target": target, "author": "ann", "text": text}


def test_save_persists_to_disk_before_ack(server, bundle):
    status, body = post(server, {"revision": 0, "comment": comment("c1")})
    assert status == 200 and body["comments"]["revision"] == 1
    on_disk = disk(bundle)
    assert on_disk["revision"] == 1 and on_disk["comments"][0]["text"] == "looks good"
    assert on_disk["comments"][0]["created_at"]


def test_stale_revision_conflicts_and_changes_nothing(server, bundle):
    post(server, {"revision": 0, "comment": comment("c1")})
    before = (bundle.path / "plan.html").read_bytes()
    status, body = post(server, {"revision": 0, "comment": comment("c2", "late")})
    assert status == 409 and body["revision"] == 1
    assert (bundle.path / "plan.html").read_bytes() == before


def test_retry_of_same_comment_is_idempotent(server, bundle):
    post(server, {"revision": 0, "comment": comment("c1")})
    status, body = post(server, {"revision": 0, "comment": comment("c1")})
    assert status == 200 and body["idempotent"] and len(disk(bundle)["comments"]) == 1


@pytest.mark.parametrize("kwargs,code", [
    ({"token": "wrong"}, 403), ({"token": ""}, 403), ({"origin": None}, 403),
    ({"origin": "http://evil.example"}, 403), ({"host": "evil.example"}, 403),
    ({"raw": b"x" * (70 * 1024)}, 413), ({"raw": b"{not json"}, 400), ({"ctype": "text/plain"}, 415),
])
def test_unauthorized_or_malformed_writes_rejected(server, bundle, kwargs, code):
    before = (bundle.path / "plan.html").read_bytes()
    status, _ = post(server, {"revision": 0, "comment": comment("c1")}, **kwargs)
    assert status == code
    assert (bundle.path / "plan.html").read_bytes() == before


@pytest.mark.parametrize("bad", [{"id": "../../etc"}, {"author": ""}, {"text": ""}, {"text": "x" * 9000},
                                 {"target": ""}])
def test_invalid_fields_rejected(server, bad):
    status, _ = post(server, {"revision": 0, "comment": {**comment("c1"), **bad}})
    assert status == 400


def test_hostile_content_round_trips_safely(server, bundle):
    status, _ = post(server, {"revision": 0, "comment": comment("c1", HOSTILE)})
    assert status == 200
    text = (bundle.path / "plan.html").read_text()
    assert "<script>alert(1)</script>" not in text and "<img src=x" not in text
    assert text.count("</script>") == text.count("<script")
    assert disk(bundle)["comments"][0]["text"] == HOSTILE


def test_read_only_file_reports_not_saved(server, bundle):
    path = bundle.path / "plan.html"
    before = path.read_bytes()
    path.chmod(stat.S_IRUSR | stat.S_IRGRP | stat.S_IROTH)
    try:
        status, body = post(server, {"revision": 0, "comment": comment("c1")})
    finally:
        path.chmod(0o644)
    assert status == 403 and "NOT saved" in body["error"]
    assert path.read_bytes() == before


def test_get_serves_page_with_token_but_never_writes_it(server, bundle):
    status, body = get(server, "/")
    assert status == 200 and f'content="{server.token}"' in body.decode()
    assert server.token not in (bundle.path / "plan.html").read_text()
    assert get(server, "/", host="evil.example:80")[0] == 403


def test_get_confined_to_bundle(server, bundle, tmp_path):
    (tmp_path / "secret.txt").write_text("secret")
    (bundle.path / "plan-assets/link.txt").symlink_to(tmp_path / "secret.txt")
    assert get(server, "/plan.yaml")[0] == 200
    assert get(server, "/../secret.txt")[0] == 404
    assert get(server, "/%2e%2e/secret.txt")[0] == 404
    assert get(server, "/plan-assets/link.txt")[0] == 404
    assert get(server, "/execution/state.json")[0] == 404


def test_concurrent_saves_lose_nothing(server, bundle):
    results = []

    def go(i):
        results.append(post(server, {"revision": 0, "comment": comment(f"c{i}", f"from {i}")})[0])

    threads = [threading.Thread(target=go, args=(i,)) for i in range(16)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(results) == [200] + [409] * 15
    assert len(disk(bundle)["comments"]) == 1
    for i in range(8):
        rev = disk(bundle)["revision"]
        post(server, {"revision": rev, "comment": comment(f"r{i}")})
    assert disk(bundle)["revision"] == 9


def test_restart_and_rerender_preserve_comments(bundle):
    srv, _ = smod.start(bundle)
    post(srv, {"revision": 0, "comment": comment("c1")})
    post(srv, {"revision": 1, "comment": comment("c2", target="s2")})
    srv.shutdown()
    srv.server_close()
    srv2, _ = smod.start(bundle)
    try:
        assert [c["id"] for c in disk(bundle)["comments"]] == ["c1", "c2"]
        assert b'"c2"' in get(srv2, "/")[1]
        rmod.render(bundle)
        assert disk(bundle)["revision"] == 2
        status, _ = post(srv2, {"revision": 2, "comment": comment("c3")})
        assert status == 200 and len(disk(bundle)["comments"]) == 3
    finally:
        srv2.shutdown()
        srv2.server_close()


def test_orphaned_target_kept_after_definition_change(bundle):
    srv, _ = smod.start(bundle)
    post(srv, {"revision": 0, "comment": comment("c1", target="s2")})
    srv.shutdown()
    srv.server_close()
    plan = yaml.safe_load((bundle.path / "plan.yaml").read_text())
    plan["steps"] = plan["steps"][:1]
    (bundle.path / "plan.yaml").write_text(yaml.safe_dump(plan))
    bmod.freeze(bundle, cfgmod.resolve(bundle.path.parent.parent))
    out = rmod.render(bundle)
    assert out == {**out, "comments": 1, "orphaned": 1}


def test_feedback_import_snapshots_without_editing_plan(server, bundle, run_cli):
    post(server, {"revision": 0, "comment": comment("c1", "fix step 2")})
    plan_before = (bundle.path / "plan.yaml").read_bytes()
    digest = bundle.definition_digest()
    code, out = run_cli("feedback", "import", bundle.path)
    assert code == 0 and out["comments"] == 1
    snap = json.loads((bundle.path / out["snapshot"]).read_text())
    assert snap["comment_ids"] == ["c1"] and len(snap["html_sha256"]) == 64
    assert (bundle.path / out["snapshot"]).with_suffix(".md").read_text().count("fix step 2") == 1
    assert (bundle.path / "plan.yaml").read_bytes() == plan_before and bundle.definition_digest() == digest


def test_symlinked_plan_html_refused(bundle, tmp_path):
    from momotron_lib.errors import MomoError

    target = tmp_path / "elsewhere.html"
    os.replace(bundle.path / "plan.html", target)
    (bundle.path / "plan.html").symlink_to(target)
    with pytest.raises(MomoError, match="regular file"):
        smod.ReviewServer(bundle)


# ------------------------------------------------------------------ browser


def wait_status(page, prefix):
    """Wait for the save status without page-side eval: the served CSP forbids 'unsafe-eval',
    which a string predicate to wait_for_function needs. Locator assertions do not."""
    from playwright.sync_api import expect

    expect(page.locator("#comment-status")).to_have_text(re.compile("^" + re.escape(prefix)), timeout=15000)


@pytest.mark.slow
def test_browser_save_reload_restart_rerender(bundle, browser):
    srv, _ = smod.start(bundle)
    page = browser.new_page()
    try:
        page.goto(srv.url)
        assert page.is_visible("#comment-form")
        page.click('[id="node-s1"]')
        page.fill("#comment-author", "ann")
        page.fill("#comment-text", HOSTILE)
        page.click("#comment-save")
        wait_status(page, "Saved")
        on_disk = disk(bundle)
        assert [c["text"] for c in on_disk["comments"]] == [HOSTILE]  # disk, not memory
        page.reload()
        page.click('[id="node-s1"]')
        assert HOSTILE.split("\n")[0][:20] in page.text_content("#comment-list")
        assert page.evaluate("document.querySelectorAll('#comment-list img, #comment-list script').length") == 0
    finally:
        page.close()
        srv.shutdown()
        srv.server_close()
    rmod.render(bundle)
    srv2, _ = smod.start(bundle)
    page = browser.new_page()
    try:
        page.goto(srv2.url)
        page.click('[id="node-s1"]')
        assert "ann:" in page.text_content("#comment-list")
    finally:
        page.close()
        srv2.shutdown()
        srv2.server_close()


@pytest.mark.slow
def test_browser_stale_save_keeps_draft(bundle, browser):
    srv, _ = smod.start(bundle)
    a, b = browser.new_page(), browser.new_page()
    try:
        for p in (a, b):
            p.goto(srv.url)
            p.click('[id="node-s2"]')
            p.fill("#comment-author", "rev")
        a.fill("#comment-text", "first")
        a.click("#comment-save")
        wait_status(a, "Saved")
        b.fill("#comment-text", "second draft")
        b.click("#comment-save")
        wait_status(b, "Not saved")
        assert "another reviewer saved first" in b.text_content("#comment-status")
        assert b.input_value("#comment-text") == "second draft"
        assert [c["text"] for c in disk(bundle)["comments"]] == ["first"]
    finally:
        a.close()
        b.close()
        srv.shutdown()
        srv.server_close()
