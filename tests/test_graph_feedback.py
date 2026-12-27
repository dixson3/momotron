import json
from concurrent.futures import ThreadPoolExecutor

import pytest
from momotron_lib import render, serve

pytestmark = [pytest.mark.req("REQ-MOMO-010"), pytest.mark.req("REQ-MOMO-009")]


def test_reused_comment_id_requires_identical_content(tmp_path):
    page = tmp_path / "plan.html"
    page.write_text("<html><body>" + render.review_scripts({"nodes": {}}) + "</body></html>")
    server = serve.ReviewServer(tmp_path)
    try:
        comment = {"id": "first", "target": "plan", "author": "Alice", "text": "Original"}
        assert server.save_comment(0, comment)[0] == 200
        saved = page.read_bytes()
        assert server.save_comment(0, comment)[1]["idempotent"] is True
        assert server.save_comment(1, {**comment, "text": "Different"})[0] == 409
        assert page.read_bytes() == saved
    finally:
        server.server_close()


def test_concurrent_feedback_imports_keep_separate_snapshots(tmp_path):
    revision = "a" * 64
    (tmp_path / "plan.html").write_text(
        f'<meta name="momotron-revision" content="{revision}">' + render.review_scripts({"nodes": {}})
    )
    with ThreadPoolExecutor(max_workers=4) as executor:
        snapshots = list(executor.map(lambda _: serve.import_feedback(tmp_path), range(8)))
    assert len({entry["snapshot"] for entry in snapshots}) == 8
    for entry in snapshots:
        path = tmp_path / entry["snapshot"]
        assert json.loads(path.read_text())["definition_digest"] == revision
        assert path.with_suffix(".md").is_file()


def test_rerender_keeps_comments_saved_after_page_was_built(tmp_path):
    page = tmp_path / "plan.html"
    initial = render.review_scripts({"nodes": {"old": {}}})
    render.publish_page(page, initial)
    updated = render.review_scripts({"nodes": {"new": {}}})
    server = serve.ReviewServer(tmp_path)
    try:
        comment = {"id": "first", "target": "old", "author": "Alice", "text": "Saved during render"}
        assert server.save_comment(0, comment)[0] == 200
        result = render.publish_page(page, updated)
        assert result["orphaned"] == 1
        saved = render.extract_comments(page.read_text())
        assert saved["revision"] == 1
        assert saved["comments"][0]["text"] == comment["text"]
    finally:
        server.server_close()


def test_feedback_preserves_plan_profile_in_both_formats(tmp_path):
    (tmp_path / "plan.html").write_text(render.review_scripts({"nodes": {}}))
    snapshot = tmp_path / serve.import_feedback(tmp_path)["snapshot"]
    assert json.loads(snapshot.read_bytes())["okf_spec"] == "MOMOTRON-PLAN"
    assert "okf_spec: MOMOTRON-PLAN" in snapshot.with_suffix(".md").read_text().split("---")[1].splitlines()
