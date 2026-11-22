"""Planning bindings, literal requests and consistent write permissions (REQ-MOMO-014,
REQ-MOMO-007.c; acceptance findings A1-A3 of the supervised-execution plan)."""

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml
from conftest import ROOT, SKILL, entry_script_env
from helpers import make_project, process_doc
from momotron_lib import adapters as A
from momotron_lib import adapters_ext as AX
from momotron_lib import bundle as bmod
from momotron_lib import config as cfgmod
from momotron_lib import graph as gmod
from momotron_lib import planning as P
from momotron_lib import runner as R
from momotron_lib.errors import MomoError
from test_planning import SCOPE_GATE, Worker, drive, start

pytestmark = pytest.mark.req("REQ-MOMO-014")
CLI = SKILL / "scripts" / "momotron.py"
INVESTIGATOR = process_doc(
    "planning-investigate",
    nodes=[
        {"id": "start", "type": "start"},
        {
            "id": "investigate",
            "type": "task",
            "title": "Investigate the checkout",
            "executor": {"kind": "agent", "role": "agents/investigator.md", "cwd": "repo"},
        },
        {"id": "end", "type": "end"},
    ],
    edges=[{"from": "start", "to": "investigate"}, {"from": "investigate", "to": "end"}],
    kind="planning",
    description="Investigate a bound repository before drafting.",
)
BOUND = [(INVESTIGATOR, {"agents/investigator.md": "# Investigator\nRead the bound checkout.\n"})]


def cli(cwd: Path, tmp_path: Path, *args) -> tuple[int, dict]:
    p = subprocess.run(
        [sys.executable, str(CLI), *map(str, args)],
        cwd=cwd,
        capture_output=True,
        text=True,
        env=entry_script_env(tmp_path),
        timeout=120,
    )
    try:
        return p.returncode, json.loads(p.stdout)
    except json.JSONDecodeError as e:
        raise AssertionError(f"not a JSON envelope (exit {p.returncode}): {p.stdout!r} {p.stderr!r}") from e


@pytest.fixture
def bound_proj(tmp_path, monkeypatch):
    return make_project(tmp_path, monkeypatch, processes=BOUND)


@pytest.fixture
def checkout(tmp_path):
    d = tmp_path / "checkout"
    d.mkdir()
    (d / "README.md").write_text("the repository under investigation\n")
    return d


def bind(b, *items):
    bmod.record_bindings(b, bmod.parse_bindings(b, list(items), P.binding_names(b)))


# ------------------------------------------------------------ literal requests


def test_long_unicode_multiline_request_is_stored_verbatim(tmp_path):
    proj = tmp_path / "p"
    proj.mkdir()
    assert cli(proj, tmp_path, "init", "--engine", "yaml")[0] == 0
    text = (
        "Please investigate the configuration — résumé, 日本語, emoji 🚀 — and propose a durable "
        "implementation.\r\n\n  indented line\twith tab\n"
    ) * 12
    assert len(text.encode()) > 1024  # longer than any platform filename limit
    code, out = cli(
        proj,
        tmp_path,
        "plan",
        "start",
        "demo",
        "--objective",
        "Assess",
        "--actor",
        "alice",
        "--request",
        text,
    )
    assert code == 0 and out["result"] == "ok", out
    stored = (Path(out["bundle"]) / "references" / "request.md").read_bytes().decode("utf-8")
    assert stored == text and "warnings" not in out


def test_existing_file_looking_literal_stays_literal_with_a_warning(tmp_path):
    proj = tmp_path / "p"
    proj.mkdir()
    cli(proj, tmp_path, "init", "--engine", "yaml")
    (proj / "notes.txt").write_text("file contents must not be read\n")
    code, out = cli(
        proj,
        tmp_path,
        "plan",
        "start",
        "demo",
        "--objective",
        "x",
        "--actor",
        "alice",
        "--request",
        "notes.txt",
    )
    assert code == 0
    assert (Path(out["bundle"]) / "references/request.md").read_text() == "notes.txt"
    assert any("--request-file" in w for w in out["warnings"])


def test_request_file_is_read_verbatim_and_errors_stay_json(tmp_path):
    proj = tmp_path / "p"
    proj.mkdir()
    cli(proj, tmp_path, "init", "--engine", "yaml")
    src = proj / "ask.md"
    src.write_bytes("line one\r\nline two — ünïcode\n\n".encode())
    code, out = cli(
        proj, tmp_path, "plan", "start", "a", "--objective", "x", "--actor", "alice", "--request-file", src
    )
    assert code == 0
    assert (Path(out["bundle"]) / "references/request.md").read_bytes() == src.read_bytes()
    code, out = cli(
        proj,
        tmp_path,
        "plan",
        "start",
        "b",
        "--objective",
        "x",
        "--actor",
        "alice",
        "--request",
        "x",
        "--request-file",
        src,
    )
    assert code != 0 and out["result"] == "error" and out["error"]["code"] == "argument-conflict"
    code, out = cli(
        proj,
        tmp_path,
        "plan",
        "start",
        "c",
        "--objective",
        "x",
        "--actor",
        "alice",
        "--request-file",
        proj / "missing.md",
    )
    assert code != 0 and out["error"]["code"] == "request-file-unreadable"
    assert not (proj / "Momotron" / "b").exists() and not (proj / "Momotron" / "c").exists()


# ------------------------------------------------------------ planning bindings


def test_objective_only_bound_investigator_runs_through_draft_publication(tmp_path, monkeypatch, checkout):
    """CLI: objective-only start, then `run --bind repo=...` for a repository-bound investigator."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    proj = make_project(tmp_path, monkeypatch, processes=BOUND)
    code, out = cli(
        proj, tmp_path, "plan", "start", "demo", "--objective", "Inspect this checkout", "--actor", "alice"
    )
    assert code == 0 and out["planning_bindings"] == {"repo": ["workflow:planning/investigate/investigate"]}
    b = bmod.Bundle(out["bundle"])
    assert b.plan().get("bindings") in (None, {})  # no product plan declares it
    code, out = cli(proj, tmp_path, "run", "demo", "--bind", f"repo={checkout}")
    assert code == 10 and out["node"] == "planning/scope/capture", out
    cfg = cfgmod.resolve(proj)
    w = Worker()
    # the session that received the CLI hand-off submits it, as the skill instructs
    R.submit(b, out["attempt"], w(json.loads(Path(out["packet_path"]).read_text())), cfg=cfg)
    drive(b, cfg, w)
    R.gate(b, SCOPE_GATE, "approve", "alice", "scope ok")
    out = drive(b, cfg, w)
    pk = w.packets["planning/investigate/investigate"]
    assert pk["working_dir"] == str(checkout.resolve())
    assert pk["bindings"] == {"repo": str(checkout.resolve())}
    st = b.ledger().read()
    assert st["planning"]["candidate"]["revision"] == 1  # the draft was published
    assert P.binding_names(b, st)["repo"]  # still declared after publication
    assert st["bindings"] == {"repo": str(checkout.resolve())}


def test_explicitly_declared_planning_binding_at_start(tmp_path, checkout):
    proj = tmp_path / "p"
    proj.mkdir()
    cli(proj, tmp_path, "init", "--engine", "yaml")
    code, out = cli(
        proj,
        tmp_path,
        "plan",
        "start",
        "demo",
        "--objective",
        "x",
        "--actor",
        "alice",
        "--planning-binding",
        "repo",
        "--bind",
        f"repo={checkout}",
    )
    assert code == 0 and out["planning_bindings"] == {"repo": ["declared"]}
    st = bmod.Bundle(out["bundle"]).ledger().read()
    assert st["bindings"] == {"repo": str(checkout.resolve())}
    code, out = cli(
        proj,
        tmp_path,
        "plan",
        "start",
        "bad",
        "--objective",
        "x",
        "--actor",
        "alice",
        "--planning-binding",
        "bundle",
    )
    assert out["error"]["code"] == "binding-invalid"


def test_binding_validation_precedence_and_collision(bound_proj, checkout, tmp_path):
    b, _cfg = start(bound_proj)
    other = tmp_path / "other"
    other.mkdir()
    for items, code in (
        (["bundle=/tmp"], "binding-reserved"),
        ([f"repo={checkout}", f"repo={other}"], "binding-duplicate"),
        ([f"repo={tmp_path / 'absent'}"], "binding-invalid"),
        ([f"nope={checkout}"], "binding-unknown"),
        (["repo"], "binding-invalid"),
    ):
        with pytest.raises(MomoError) as ei:
            bmod.parse_bindings(b, items, P.binding_names(b))
        assert ei.value.code == code, items
    # a product plan declaring the same logical name shares the one binding (no collision)
    doc = yaml.safe_load((b.path / "plan.yaml").read_text())
    doc["bindings"] = {"repo": {"description": "the checkout"}, "docs": {"description": "docs"}}
    (b.path / "plan.yaml").write_text(yaml.safe_dump(doc))
    bind(b, f"repo={checkout}", f"docs={other}")
    bind(b, f"repo={other}")  # a later binding of a name replaces it; other names are kept
    assert b.ledger().read()["bindings"] == {"repo": str(other.resolve()), "docs": str(other.resolve())}


def test_relocated_bundle_requires_rebinding_not_a_guess(bound_proj, checkout, tmp_path):
    b, cfg = start(bound_proj)
    bind(b, f"repo={checkout}")
    w = Worker()
    drive(b, cfg, w)
    R.gate(b, SCOPE_GATE, "approve", "alice", "scope ok")
    # move the whole project and the checkout: the recorded path no longer exists
    moved = tmp_path / "moved"
    shutil.move(str(bound_proj), moved / "proj")
    new_checkout = moved / "checkout"
    shutil.move(str(checkout), new_checkout)
    b2 = bmod.Bundle(moved / "proj" / b.path.relative_to(bound_proj))
    cfg2 = cfgmod.resolve(moved / "proj")
    with pytest.raises(MomoError) as ei:
        drive(b2, cfg2, w)
    assert ei.value.code == "binding-stale"
    assert "repo" in P.binding_names(b2)  # the logical name survives relocation
    bind(b2, f"repo={new_checkout}")
    drive(b2, cfg2, w)
    assert w.packets["planning/investigate/investigate"]["working_dir"] == str(new_checkout.resolve())


# ------------------------------------------------------------ write permissions


def _scope_paths(pk):
    return [a["path"] for a in pk["write_scope"]["allowed"]]


def _assert_scoped(pk):
    b = pk["bundle"]
    allowed = _scope_paths(pk)
    assert pk["result_path"] in allowed and pk["artifact_dir"] + "/" in allowed
    assert not any(p.rstrip("/") in (f"{b}/execution", b) for p in allowed)  # no broad grant
    protected = pk["write_scope"]["protected"]
    assert f"{b}/plan.yaml" in protected and f"{b}/execution/state.json" in protected
    for text in (pk["instructions"], pk["permissions"]):
        assert "Never edit execution/" not in text
    for p in allowed:
        assert p in pk["permissions"]


def test_planning_stage_review_and_product_packets_scope_writes_consistently(tmp_path, monkeypatch):
    proj = make_project(tmp_path, monkeypatch)
    b, cfg = start(proj)
    w = Worker()
    drive(b, cfg, w)
    R.gate(b, SCOPE_GATE, "approve", "alice", "scope ok")
    drive(b, cfg, w)
    draft = w.packets["planning/draft/draft"]
    _assert_scoped(draft)
    assert draft["candidate_dir"] + "/" in _scope_paths(draft)
    assert draft["candidate_dir"].startswith(draft["bundle"] + "/execution/attempts/")
    capture = w.packets["planning/scope/capture"]
    _assert_scoped(capture)
    assert "candidate_dir" not in capture and not any("candidate" in p for p in _scope_paths(capture))
    R.start_review(b, "alice")
    drive(b, cfg, w)
    review = w.packets["review/check"]
    _assert_scoped(review)
    assert review["bundle"] + "/reviews/" in _scope_paths(review)


def test_command_and_acpx_prompts_render_the_packet_permissions(tmp_path, monkeypatch, checkout):
    from helpers import approve_plan, make_bundle, plan_doc

    proj = make_project(tmp_path, monkeypatch)
    doc = plan_doc()
    doc["bindings"] = {"repo": {"description": "checkout"}}
    for s in doc["steps"]:
        s.setdefault("executor", {"kind": "agent", "role": "worker"})["cwd"] = "repo"
    b, cfg = make_bundle(proj, doc)
    bmod.freeze(b, cfg)
    approve_plan(b)
    bind(b, f"repo={checkout}")
    claimed = R.claim(b)
    pk = claimed["packet"]
    _assert_scoped(pk)
    assert pk["working_dir"] + "/" in _scope_paths(pk)  # product edit-working-dir
    acpx = AX.render_prompt(claimed)
    assert pk["permissions"] in acpx and "Never edit execution/" not in acpx
    ad = AX.CommandAdapter({"argv": [sys.executable, "-c", "pass"], "timeout": 30})
    ad.dispatch(b, claimed)
    prompt = Path(claimed["packet_path"]).with_name("prompt.txt").read_text()
    assert prompt == acpx
    current = json.loads(Path(claimed["packet_path"]).read_text())
    assert current["permissions"] == pk["permissions"]  # current session reads the same packet
    assert A.CurrentSession().name == "current"


def test_this_bundles_implementation_roles_get_unambiguous_permissions(tmp_path):
    """Render a real packet for the supervised-execution bundle's own implementation role."""
    src = ROOT / "Momotron" / "supervised-execution"
    if not (src / "plan.yaml").is_file():
        pytest.skip("supervised-execution bundle not present in this checkout")
    dst = tmp_path / "supervised-execution"
    dst.mkdir()
    for m in ("plan.yaml", "plan-assets", "processes", "references"):
        (shutil.copytree if (src / m).is_dir() else shutil.copy2)(src / m, dst / m)
    b = bmod.Bundle(dst)
    repo = tmp_path / "repo"
    repo.mkdir()
    ctx = R.load(b)  # the copy has no execution/: a fresh, unapproved ledger in tmp_path
    ctx.state["bindings"] = {"repo": str(repo)}
    g = gmod.build_product_graph(b)
    run = {
        "id": "product",
        "kind": "product",
        "digest": ctx.digest,
        "nodes": {n: {"state": "pending", "attempts": [], "cycles": 0} for n in g.nodes},
    }
    pk = R.build_packet(ctx, run, g.nodes["planning-inputs"], "product:planning-inputs#1")
    assert pk["role"]["path"] == "plan-assets/roles/implementation-worker.md"
    _assert_scoped(pk)
    assert pk["working_dir"] + "/" in _scope_paths(pk)
    assert (
        f"{dst}/execution/attempts/ (every other attempt, and this attempt's packet.json)"
        in (pk["write_scope"]["protected"])
    )
