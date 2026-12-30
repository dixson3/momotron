# Copyright (c) 2026 James Dixson (dixson3). MIT License.
"""momotron-graph-runtime `layout`: portable plan directories, one store per run, the capability
gate. Layout integration tests use the real installed pim binding (only `capabilities` is ever
replaced)."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest
from conftest import SKILL
from momotron_lib import config as C
from momotron_lib import graph_layout as G
from momotron_lib import graph_paths as paths
from momotron_lib import pim_backend as PB
from momotron_lib.errors import MomoError
from pim_helpers import PLAN_EDN, RESEARCH

pytestmark = [pytest.mark.pim, pytest.mark.req("REQ-MOMO-004"), pytest.mark.req("REQ-MOMO-019")]

ENTRY = SKILL / "scripts" / "momotron.py"
BAD_PLAN = '(pim {:format :pim/document :version 1 :role :definition :id "bad"}\n  (namespace work {:app issue}\n    (issue a {:title "A"})\n    (depends-on d1 a missing)))\n'


def _owners(marker: str) -> list[str]:
    p = subprocess.run(["ps", "-axo", "pid=,command="], capture_output=True, text=True, check=True)
    return [line for line in p.stdout.splitlines() if "pim-owner" in line and marker in line]


@pytest.fixture(autouse=True)
def no_leaked_owners(tmp_path):
    """Owner hygiene: no pim store owner serving a store under this test's tmp dir survives, and
    no EDN run store ever had one: its directory holds only the store file and its lock (an
    owner would have left ``owner/`` and ``native/`` beside it)."""
    assert _owners(str(tmp_path.resolve())) == []
    yield
    left = _owners(str(tmp_path.resolve()))
    for line in left:  # do not leak into other tests even when failing
        subprocess.run(["kill", line.split()[0]], check=False)
    assert left == [], left
    for f in tmp_path.rglob(G.EDN_STORE_FILE):
        if f.parent.name == G.STORE_DIRNAME:
            assert {p.name for p in f.parent.iterdir()} <= {"store.edn", "store.edn.lock"}, f.parent


@pytest.fixture
def site(pim_binding) -> Path:
    return Path(pim_binding.__file__).resolve().parents[1]


@pytest.fixture
def project(tmp_path) -> Path:
    root = tmp_path / "my project with spaces"
    root.mkdir()
    return root


def _env(tmp_path: Path, site: Path | None) -> dict:
    env = {k: v for k, v in os.environ.items() if k not in ("PYTHONPATH", "VIRTUAL_ENV")}
    env = {k: v for k, v in env.items() if not k.startswith("MOMOTRON_PIM")}
    env["XDG_CONFIG_HOME"] = str(tmp_path / "xdg")
    if site is not None:
        env["MOMOTRON_PIM_SITE"] = str(site)
    return env


def cli(tmp_path, site, *args, cwd=None) -> tuple[int, dict]:
    """The CLI in a new process (a fresh interpreter, binding and store handle)."""
    p = subprocess.run(
        [sys.executable, str(ENTRY), *map(str, args)],
        capture_output=True,
        text=True,
        env=_env(tmp_path, site),
        cwd=str(cwd or tmp_path),
        timeout=300,
    )
    try:
        return p.returncode, json.loads(p.stdout)
    except ValueError:
        raise AssertionError(f"non-JSON output for {args}: {p.stdout!r} {p.stderr!r}") from None


def _manifest(run_dir: Path) -> dict:
    return json.loads((run_dir / "inputs" / "manifest.json").read_text())


# ------------------------------------------------- clause: create and reopen with spaces


@pytest.mark.parametrize("backend", ["edn", "ladybug"])
def test_create_and_reopen_a_plan_in_a_path_containing_spaces(pim_binding, site, project, tmp_path, backend):
    _project_config(project, store=backend)  # the CLI below creates its rerun on the same backend
    pd = G.create_plan(project, "demo")
    assert " " in str(pd.path) and pd.path == (project / ".momotron/plans/demo").resolve()
    out = G.start(pd, pim_binding, backend=backend)  # in-process; all handles are closed on return
    rid, uuid = out["run_id"], out["store"]["store_uuid"]
    run_dir = pd.runs_dir / rid
    assert (run_dir / "store").is_dir() and (run_dir / "run.json").is_file()
    assert (
        out["store"]["dsn"] == f"{backend}:run/{rid}/store" + ("/store.edn" if backend == "edn" else "")
        and out["store"]["backend"] == backend
    )
    assert [r["alias"] for r in out["ready"]] == ["delivery", "design"]

    # inputs pinned with digests: the plan bytes, its pim digest, the tools that ran it
    m = _manifest(run_dir)
    assert m["plan"]["source_sha256"] == G.sha256_file(run_dir / "inputs" / "plan.edn")
    assert (
        m["plan"]["digest"]
        == pim_binding.doc_validate(str(run_dir / "inputs" / "plan.edn"))["semantic_sha256"]
    )
    assert (pd.revisions_dir / f"{m['plan']['digest']}.edn").is_file()
    assert m["tools"]["pim"]["manifest_sha256"] == pim_binding.capabilities()["sha256"]
    assert m["tools"]["pim"]["source_revision"] == pim_binding.capabilities()["build"]["source_revision"]
    assert m["tools"]["pim"]["library_sha256"] and m["tools"]["momotron"]["version"]
    meta = json.loads((run_dir / "run.json").read_text())
    assert meta["inputs_manifest_sha256"] == G.sha256_file(run_dir / "inputs" / "manifest.json")

    # reopen from a new process, by plan name, from an unrelated cwd: same run, same store
    code, re = cli(tmp_path, site, "graph", "resume", "demo", "--project", project, cwd=tmp_path)
    assert code == 0, re
    assert (re["run_id"], re["store"]["store_uuid"]) == (rid, uuid)
    assert Path(re["store"]["path"]) == run_dir / "store"
    assert [r["alias"] for r in re["ready"]] == ["delivery", "design"]
    # ... and by plan directory path, naming the run
    code, re2 = cli(tmp_path, site, "graph", "resume", pd.path, "--run", rid, "--project", project)
    assert code == 0 and re2["store"]["store_uuid"] == uuid

    # starting again is refused: reopen or rerun explicitly
    code, again = cli(tmp_path, site, "graph", "start", "demo", "--project", project)
    assert code == 2 and again["error"]["code"] == "run-exists"

    # explicit rerun: a fresh run id and store that records the source run's plan digest
    code, rr = cli(tmp_path, site, "graph", "rerun", "demo", "--project", project)
    assert code == 0, rr
    assert rr["run_id"] != rid and rr["store"]["store_uuid"] != uuid
    assert rr["store"]["dsn"] == f"{backend}:run/{rr['run_id']}/store" + (
        "/store.edn" if backend == "edn" else ""
    )
    assert rr["rerun_of"] == {"run_id": rid, "plan_digest": m["plan"]["digest"], "store_uuid": uuid}
    assert rr["pinned_plan"]["digest"] == m["plan"]["digest"]
    # resume now defaults to the latest run; the first run's store is untouched
    code, latest = cli(tmp_path, site, "graph", "resume", "demo", "--project", project)
    assert latest["run_id"] == rr["run_id"]
    code, first = cli(tmp_path, site, "graph", "resume", "demo", "--run", rid, "--project", project)
    assert first["store"]["store_uuid"] == uuid

    code, shown = cli(tmp_path, site, "graph", "show", "demo", "--project", project)
    assert [r["run_id"] for r in shown["runs"]] == [rid, rr["run_id"]]
    assert shown["latest"] == rr["run_id"]


def test_rerun_of_an_edited_plan_pins_the_new_revision_and_references_the_source(pim_binding, project):
    pd = G.create_plan(project, "edits")
    first = G.start(pd, pim_binding)
    src_digest = first["pinned_plan"]["digest"]
    pd.plan_file.write_text(pd.plan_file.read_text().replace('"Record the design"', '"Write the design"'))
    same = G.rerun(pd, pim_binding)  # default: the source run's pinned revision
    assert same["pinned_plan"]["digest"] == src_digest
    cur = G.rerun(pd, pim_binding, source_run=first["run_id"], revision="current")
    assert cur["pinned_plan"]["digest"] != src_digest
    assert cur["rerun_of"]["plan_digest"] == src_digest
    assert sorted(pd.revisions()) == sorted({src_digest, cur["pinned_plan"]["digest"]})
    by_digest = G.rerun(pd, pim_binding, revision=src_digest)
    assert by_digest["pinned_plan"]["digest"] == src_digest
    assert len({r["store"]["store_uuid"] for r in (first, same, cur, by_digest)}) == 4


def test_relative_file_dsns_resolve_against_the_plan_directory(pim_binding, project, tmp_path, monkeypatch):
    pd = G.create_plan(project, "dsn")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    assert pd.resolve("file:runs/x/inputs/plan.edn") == pd.path / "runs/x/inputs/plan.edn"
    assert pd.resolve("ladybug:runs/x/store") == pd.path / "runs/x/store"
    assert G.resolve_dsn(pd.state_base, "file:/abs/file.edn") == Path("/abs/file.edn")
    for dsn in ("file:/abs/file.edn", "file:../escape.edn", f"file:{pd.state_base}/inside.edn"):
        with pytest.raises(MomoError) as exc:
            pd.resolve(dsn)
        assert exc.value.code == "state-path-invalid"
    for path in (pd.state_base / "../escape.edn", pd.state_base.parent / "other/plan.edn"):
        with pytest.raises(MomoError) as exc:
            pd.reference(path)
        assert exc.value.code == "state-path-invalid"
    with pytest.raises(MomoError) as ei:
        pd.resolve("https://example.invalid/plan.edn")
    assert ei.value.code == "dsn-unsupported"
    out = G.start(pd, pim_binding)  # cwd is unrelated: the store and plan DSNs are plan-relative
    meta = json.loads((pd.runs_dir / out["run_id"] / "run.json").read_text())
    assert meta["store"]["dsn"] == f"edn:run/{out['run_id']}/store/store.edn"  # the default backend
    assert pd.resolve(meta["store"]["dsn"]) == pd.runs_dir / out["run_id"] / "store" / "store.edn"
    assert pd.run(out["run_id"]).store_dir == pd.runs_dir / out["run_id"] / "store"
    assert meta["plan"]["inputs"] == f"file:run/{out['run_id']}/inputs/plan.edn"
    assert pd.resolve(meta["plan"]["inputs"]).is_file()
    assert not list(elsewhere.iterdir())  # nothing was written relative to the cwd


# --------------------------------------------------- clause: validates and instantiates


def test_definition_validates_and_instantiates_into_the_run_store(pim_binding, project, tmp_path):
    pd = G.create_plan(project, "research", template=PLAN_EDN)
    out = G.start(pd, pim_binding, process_dirs={"research": RESEARCH})
    # parity with pim's own instantiation of the same definition
    inst = tmp_path / "parity.inst.edn"
    pim_binding.doc_instantiate(str(pd.plan_file), str(inst))
    expected = sorted(pim_binding.doc_ready(str(inst))["ready"])
    assert sorted(r["alias"] for r in out["ready"]) == expected
    # the invoked process is pinned (with its roles and scripts) and mounted in the same store
    m = _manifest(pd.runs_dir / out["run_id"])
    proc = m["processes"]["research"]
    pinned = pd.runs_dir / out["run_id"] / "inputs" / "processes" / "research"
    assert proc["digest"] == pim_binding.doc_validate(str(pinned / "process.edn"))["semantic_sha256"]
    assert proc["files"]["process.edn"] == G.sha256_file(pinned / "process.edn")
    assert proc["roles"] and all(k.startswith("agents/") for k in proc["roles"])
    names = {mt["name"]: mt["namespace"] for mt in out["mounts"]}
    planning = {p: m["processes"][p]["namespace"] for p in G.BUNDLED_PROCESSES}
    assert names == {
        "plan": m["plan"]["namespace"],
        "research": proc["namespace"],
        "planning": m["planning"]["namespace"],
        **planning,
    }
    # the instantiated namespace is queryable after reopening
    again = G.resume(pd, pim_binding)
    assert sorted(r["alias"] for r in again["ready"]) == expected


def test_an_invalid_plan_is_rejected_with_diagnostics_and_creates_no_run(pim_binding, project, run_cli):
    pd = G.create_plan(project, "broken")
    pd.plan_file.write_text(BAD_PLAN)
    with pytest.raises(MomoError) as ei:
        G.start(pd, pim_binding)
    assert ei.value.code.startswith("pim-")
    assert ei.value.detail["pim"]["diagnostics"] and ei.value.detail["pim"]["summary"]
    assert not pd.runs_dir.exists() and not pd.revisions_dir.exists()
    code, out = run_cli("graph", "validate", "broken", "--project", project)
    assert code == 2 and out["error"]["detail"]["pim"]["diagnostics"]
    # a valid document that is not an issue-app plan is refused too
    shutil.copyfile(RESEARCH / "process.edn", pd.plan_file)
    with pytest.raises(MomoError) as ei:
        G.start(pd, pim_binding)
    assert ei.value.code == "plan-invalid"
    assert not pd.runs_dir.exists() and not pd.revisions_dir.exists()


# ------------------------------------------ clause: unsupported capabilities, before any run


def test_supported_contract_is_accepted_only_when_advertised():
    manifest = {
        "contract": {"name": "pim-plan-contract", "version": 3, "compatible": [3]},
        "capabilities": {name: {"version": v} for name, v in G.REQUIRED_CAPABILITIES.items()},
    }
    assert G.check_capabilities(manifest) == []

    manifest["contract"]["version"] = 4
    manifest["contract"]["compatible"] = [3, 4]
    assert G.check_capabilities(manifest) == []

    manifest["contract"]["compatible"] = [4]
    assert [p["problem"] for p in G.check_capabilities(manifest)] == ["contract-unsupported"]

    # contract 2 is no longer supported: no binding that serves it has the features this
    # runtime calls
    manifest["contract"] = {"name": "pim-plan-contract", "version": 2, "compatible": [2]}
    assert [p["problem"] for p in G.check_capabilities(manifest)] == ["contract-unsupported"]


def _degraded(manifest: dict, how: str) -> dict:
    m = json.loads(json.dumps(manifest))
    if how == "missing":
        del m["capabilities"]["invoke"]
    elif how == "downgraded":
        m["capabilities"]["guarded_close"]["version"] = 1
    elif how == "attempt-identity-1":
        m["capabilities"]["attempt_identity"]["version"] = 1
    elif how == "contract-v4-only":
        m["contract"] = {"name": "pim-plan-contract", "version": 4, "compatible": [4]}
    elif how == "contract-v2":
        m["contract"] = {"name": "pim-plan-contract", "version": 2, "compatible": [2]}
    return m


@pytest.mark.parametrize(
    ("how", "expect"),
    [
        ("missing", {"capability": "invoke", "required": 2, "observed": None, "problem": "missing"}),
        ("downgraded", {"capability": "guarded_close", "required": 2, "observed": 1, "problem": "too-old"}),
        (
            "attempt-identity-1",
            {"capability": "attempt_identity", "required": 2, "observed": 1, "problem": "too-old"},
        ),
        (
            "contract-v4-only",
            {"contract": "pim-plan-contract", "required": [3], "problem": "contract-unsupported"},
        ),
        (
            "contract-v2",
            {"contract": "pim-plan-contract", "required": [3], "problem": "contract-unsupported"},
        ),
    ],
)
def test_unsupported_capabilities_are_reported_before_any_run_starts(
    pim_binding, project, monkeypatch, run_cli, how, expect
):
    pd = G.create_plan(project, "gated")
    real = pim_binding.capabilities()
    monkeypatch.setattr(pim_binding, "capabilities", lambda **kw: _degraded(real, how))
    with pytest.raises(MomoError) as ei:
        G.start(pd, pim_binding)
    e = ei.value
    assert e.code == "pim-capabilities-unsupported"
    assert [{k: p[k] for k in expect} for p in e.detail["missing"]] == [expect]
    assert e.detail["manifest_sha256"] == real["sha256"]
    assert not pd.runs_dir.exists() and not pd.revisions_dir.exists()
    code, out = run_cli("graph", "start", "gated", "--project", project)
    assert code == 2 and out["error"]["code"] == "pim-capabilities-unsupported"
    assert out["error"]["detail"]["missing"][0]["problem"] == expect["problem"]
    assert not pd.runs_dir.exists()


def _open_without_lock_option(self, store="", namespace=None, *, actor=None):
    raise AssertionError("the store was opened")


def _open_with_lock_option(self, store="", namespace=None, *, actor=None, lock_timeout_ms=None):
    raise AssertionError("the store was opened")


def _binding_without(real, feature: str):
    """The installed binding with one required binding feature removed. Its ``Pim`` is a stand-in
    whose constructor fails, so a gate that lets the call through is caught as an opened store."""
    ns: dict[str, Any] = {
        n: (lambda self, *a, **k: None) for n in G.REQUIRED_PIM_METHODS if f"Pim.{n}" != feature
    }
    no_lock = feature == "Pim(lock_timeout_ms=)"
    ns["__init__"] = _open_without_lock_option if no_lock else _open_with_lock_option
    dropped = {feature} & set(G.REQUIRED_MODULE_FUNCTIONS)

    class Binding:
        Pim = type("Pim", (), ns)

        def __getattr__(self, name):
            if name in dropped:
                raise AttributeError(name)
            return getattr(real, name)

    return Binding()


@pytest.mark.parametrize("feature", list(G.REQUIRED_BINDING_FEATURES))
def test_a_binding_without_a_required_feature_is_refused_by_name(pim_binding, project, feature):
    assert G.binding_features(pim_binding) == []  # the installed release offers them all
    stub = _binding_without(pim_binding, feature)
    assert [p["feature"] for p in G.binding_features(stub)] == [feature]

    pd = G.create_plan(project, "gated-feature")
    with pytest.raises(MomoError) as ei:
        G.start(pd, stub)
    e = ei.value
    assert e.code == "pim-capabilities-unsupported"
    assert [p["feature"] for p in e.detail["missing"]] == [feature]
    assert e.detail["missing"][0]["problem"] == "binding-feature-missing"
    assert feature in e.message and feature in e.detail["required"]["features"]
    # the binding lacks a feature, not the EDN backend, so Ladybug is not offered as a way out
    assert 'pim.store to "ladybug"' not in e.message
    assert not pd.runs_dir.exists() and not pd.revisions_dir.exists()


def test_a_refusal_lists_binding_features_beside_the_manifest_differences(pim_binding, project, monkeypatch):
    real = pim_binding.capabilities()
    monkeypatch.setattr(pim_binding, "capabilities", lambda **kw: _no_edn_runs(real, None))
    stub = _binding_without(pim_binding, "graph_import")
    pd = G.create_plan(project, "gated-both")
    with pytest.raises(MomoError) as ei:
        G.start(pd, stub, backend="edn")
    e = ei.value
    assert [G.problem_name(p) for p in e.detail["missing"]] == ["graph_import", "backends.edn"]
    assert "graph_import" in e.message and "backends.edn" in e.message
    assert 'pim.store to "ladybug"' not in e.message  # more than the EDN backend is missing
    assert not pd.runs_dir.exists() and not pd.revisions_dir.exists()


def test_graph_binding_names_a_missing_binding_feature(pim_binding, monkeypatch):
    report = G.binding_report(None)
    assert report["supported"] is True and report["stores"] == {"edn": True, "ladybug": True}
    monkeypatch.delattr(pim_binding, "graph_fork")
    report = G.binding_report(None)
    assert report["supported"] is False
    assert [p["feature"] for p in report["problems"]] == ["graph_fork"]
    assert report["stores"] == {"edn": False, "ladybug": False}


def test_resume_is_gated_before_the_store_is_opened(pim_binding, project, monkeypatch):
    pd = G.create_plan(project, "gated-resume")
    out = G.start(pd, pim_binding, backend="ladybug")
    store = pd.runs_dir / out["run_id"] / "store"
    real = pim_binding.capabilities()
    monkeypatch.setattr(pim_binding, "capabilities", lambda **kw: _degraded(real, "missing"))
    with pytest.raises(MomoError) as ei:
        G.resume(pd, pim_binding)
    assert ei.value.code == "pim-capabilities-unsupported"
    assert G.owner_status(pim_binding, store)["state"] != "running"
    with pytest.raises(MomoError):
        G.rerun(pd, pim_binding)
    assert [r["run_id"] for r in pd.runs()] == [out["run_id"]]


def test_the_runtime_requirements_match_the_installed_release(pim_binding):
    manifest = pim_binding.capabilities()
    assert G.check_capabilities(manifest) == []
    req = [f"{k}@{v}" for k, v in G.REQUIRED_CAPABILITIES.items()]
    version = max(set(manifest["contract"]["compatible"]).intersection(G.SUPPORTED_CONTRACT_VERSIONS))
    assert pim_binding.require_contract(version, req)["sha256"] == manifest["sha256"]


# ------------------------------------------------------- discovery, guidance, binding


def test_discovery_finds_plans_under_the_project_plans_root(pim_binding, project, run_cli):
    G.create_plan(project, "alpha")
    G.start(G.create_plan(project, "beta"), pim_binding)
    (project / ".momotron/plans/not-a-plan").mkdir()
    code, out = run_cli("graph", "list", "--project", project)
    assert code == 0 and [p["plan"] for p in out["plans"]] == ["alpha", "beta"]
    assert out["plans"][0]["runs"] == [] and len(out["plans"][1]["runs"]) == 1
    code, out = run_cli("graph", "new", "alpha", "--project", project)
    assert code == 2 and out["error"]["code"] == "plan-exists"


def test_configured_discovery_and_explicit_plan_paths(tmp_path, monkeypatch):
    project = tmp_path / "project"
    real_collection = project / "docs/writing/plans"
    real_collection.mkdir(parents=True)
    (project / "collection").symlink_to(real_collection, target_is_directory=True)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    cfg = C.resolve(project, ["plans_root=collection"])
    assert cfg.plans_root == real_collection
    last = G.create_plan(cfg, "zeta")
    first = G.create_plan(cfg, "alpha")
    assert first.project_root == project
    assert first.path == first.given_path == real_collection / "alpha"
    neighbor = real_collection / "markdown"
    neighbor.mkdir()
    (neighbor / "plan.md").touch()
    nested = neighbor / "nested"
    nested.mkdir()
    (nested / G.PLAN_FILE).touch()
    external = tmp_path / "external"
    external.mkdir()
    (external / G.PLAN_FILE).touch()
    escape = real_collection / "escape"
    escape.symlink_to(external, target_is_directory=True)
    redirected_file = real_collection / "redirected-file"
    redirected_file.mkdir()
    (redirected_file / G.PLAN_FILE).symlink_to(external / G.PLAN_FILE)

    assert [p["path"] for p in G.discover(cfg)] == [str(first.path), str(last.path)]
    assert G.locate(cfg, "alpha").path == first.path
    monkeypatch.chdir(tmp_path)
    with pytest.raises(MomoError, match="no plan.edn"):
        G.locate(cfg, "external")
    for name in ("escape", "redirected-file", "nested", "markdown"):
        with pytest.raises(MomoError, match="no plan.edn"):
            G.locate(cfg, name)
    assert G.locate(cfg, "./external").path == external
    assert G.locate(cfg, external).project_root == project

    switched = C.resolve(project, ["plans_root=docs/different"])
    given = project / "collection/alpha"
    pd = G.locate(switched, "project/collection/alpha")
    assert pd.path == first.path
    assert pd.given_path == given and pd.project_root == project
    assert pd.state_base == first.state_base
    with pytest.raises(MomoError, match="no plan.edn"):
        G.locate(switched, "alpha")


def test_ordinary_verbs_keep_the_selected_source(site, project, tmp_path, monkeypatch, run_cli):
    monkeypatch.setenv("MOMOTRON_PIM_SITE", str(site))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    monkeypatch.chdir(tmp_path)
    project_args = ("--project", project, "--set", "plans_root=docs/product/plans")

    def ok(*args):
        code, out = run_cli(*args, *project_args)
        assert code == 0, out
        return out

    source = ok("new", "service")["path"]
    code, out = run_cli("run", "service", "--workspace", tmp_path / "another-checkout", *project_args)
    assert code == 2 and out["error"]["code"] == "no-run"
    validated = ok("validate", "service")
    rendered = ok("render", "service")
    assert rendered["digest"] == validated["digest"]
    assert ok("feedback", "import", "service")["html_sha256"] == rendered["sha256"]
    started = ok("graph", "start", "service")
    assert ok("resume", source)["run_id"] == started["run_id"]
    assert ok("status", "service")["path"] == source
    assert not (project / ".momotron/plans").exists()


def test_custom_collections_isolate_run_revision_and_review_state(
    site, project, tmp_path, monkeypatch, run_cli
):
    monkeypatch.setenv("MOMOTRON_PIM_SITE", str(site))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))

    def ok(root, *argv):
        code, out = run_cli(*argv, "--project", project, "--set", f"plans_root={root}")
        assert code == 0, out
        return out

    first, second = "docs/plans", "docs/product/v2/plans"
    records = []
    for root in (first, second):
        source = Path(ok(root, "new", "twin")["path"])
        (source / "runs").mkdir()
        sentinel = source / "runs/untouched"
        sentinel.write_bytes(b"authored content")
        revision = Path(ok(root, "validate", "twin")["revision"])
        assert revision == Path(ok(root, "validate", "twin")["revision"])
        run = ok(root, "graph", "start", "twin")
        review = ok(root, "render", "twin")
        feedback = ok(root, "feedback", "import", "twin")
        cfg = C.resolve(project, [f"plans_root={root}"])
        plan = G.locate(cfg, "twin")
        assert plan.state_base.parent == project / ".momotron/state"
        assert len(plan.state_base.name) == 64
        assert revision.parent == plan.state_base / "run/.plan/revisions"
        assert Path(run["run_dir"]).parent == plan.state_base / "run"
        assert (plan.review_dir / feedback["snapshot"]).is_file()
        assert review["html"] == str(plan.review_dir / "plan.html")
        assert {path.name for path in source.iterdir()} == {"plan.edn", "runs"}
        assert sentinel.read_bytes() == b"authored content"
        records.append((plan, revision, run, review))

    (
        (first_plan, first_revision, first_run, first_review),
        (second_plan, second_revision, second_run, second_review),
    ) = records
    first_store = first_run["store"]["store_uuid"]
    assert first_revision.name == second_revision.name and first_revision != second_revision
    assert first_store != second_run["store"]["store_uuid"]
    assert first_review["html"] != second_review["html"]
    alias = project / "alias"
    alias.symlink_to(first_plan.path, target_is_directory=True)
    reopened = ok(second, "graph", "resume", alias)
    assert reopened["store"]["store_uuid"] == first_store
    assert ok(second, "graph", "show", alias)["latest"] == first_run["run_id"]
    rerun = ok(second, "graph", "rerun", alias, "--revision", "source")
    assert rerun["rerun_of"]["store_uuid"] == first_store
    assert ok(second, "graph", "show", alias)["latest"] == rerun["run_id"]
    assert ok(second, "graph", "show", "twin")["latest"] == second_run["run_id"]
    explicit_output = tmp_path / "review.html"
    assert ok(second, "render", alias, "--out", explicit_output)["html"] == str(explicit_output)

    external = tmp_path / "external/twin"
    external.mkdir(parents=True)
    shutil.copyfile(first_plan.plan_file, external / G.PLAN_FILE)
    external_run = ok(second, "graph", "start", external)
    run_path = Path(external_run["run_dir"])
    external_state = run_path.parents[1]
    assert external_state.parent == project / ".momotron/state"
    assert external_state not in {first_plan.state_base, second_plan.state_base}
    assert str(external) not in (run_path / G.RUN_FILE).read_text()
    assert str(external) not in (run_path / "inputs/manifest.json").read_text()
    assert list(external.iterdir()) == [external / G.PLAN_FILE]


@pytest.mark.parametrize("backend", ["edn", "ladybug"])
def test_historical_run_reopens_and_reserves_its_id(
    site, pim_binding, project, tmp_path, monkeypatch, run_cli, backend
):
    from momotron_lib import graph_planning as P
    from momotron_lib import graph_record as R

    monkeypatch.setenv("MOMOTRON_PIM_SITE", str(site))
    plan = G.create_plan(project, "history")
    allocate = plan._allocate_run_dir

    def allocate_legacy():
        fresh = allocate()
        legacy_root = plan.legacy_runs_dir
        assert legacy_root is not None
        legacy = legacy_root / fresh.name
        legacy.parent.mkdir()
        fresh.rename(legacy)
        return legacy

    with monkeypatch.context() as patch:
        patch.setattr(plan, "_allocate_run_dir", allocate_legacy)
        original = G.start(plan, pim_binding, backend=backend)
    # Historical runs predate the location-bound generation control record.
    # Model that format before copying the portable EDN fixture.
    old_root = plan.run(original["run_id"]).path
    meta_path = old_root / G.RUN_FILE
    old_meta = json.loads(meta_path.read_text())
    del old_meta["control_version"]
    G._write_json(meta_path, old_meta)
    (old_root / "control.json").unlink()
    reopen_project = project
    if backend == "edn":
        reopen_project = tmp_path / "copy"
        shutil.copytree(plan.path, reopen_project / ".momotron/plans/history")
    # Reopen Ladybug in place. Its owner pins the physical identity and location.
    reopened = G.locate(reopen_project, "history")
    rid = original["run_id"]
    historical = reopened.run(rid)
    assert historical.path == reopened.legacy_runs_dir / rid and historical.historical
    suffix = "/store.edn" if backend == "edn" else ""
    assert historical.meta["store"]["dsn"] == f"{backend}:runs/{rid}/store{suffix}"
    assert historical.meta["plan"]["inputs"] == f"file:runs/{rid}/inputs/plan.edn"
    before = (historical.path / G.RUN_FILE).read_bytes()
    code, shown = run_cli("status", "history", "--project", reopen_project)
    assert code == 0 and shown["latest"] == rid, shown
    code, resumed = run_cli("graph", "resume", "history", "--project", reopen_project, "--run", rid)
    assert code == 0 and resumed["run_dir"] == str(historical.path)
    reopened.runs_dir.mkdir(exist_ok=True)
    (reopened.runs_dir / (rid[:-2] + "02")).mkdir()
    rerun = G.rerun(reopened, pim_binding, source_run=rid, revision="source", backend=backend)
    assert rerun["run_id"].endswith("-03")
    assert rerun["store"]["dsn"] == f"{backend}:run/{rerun['run_id']}/store{suffix}"
    assert rerun["rerun_of"]["store_uuid"] == resumed["store"]["store_uuid"]
    assert Path(rerun["run_dir"]).parent == reopened.runs_dir
    assert (historical.path / G.RUN_FILE).read_bytes() == before
    assert G.show(reopened)["latest"] == rerun["run_id"]
    with G.open_run_store(pim_binding, historical) as store:
        pl = P.Planner(historical, pim_binding, store)
        R.Recorder(pl, None).publish(terminal="exception", reason="Historical archive fixture")
    code, archive = run_cli("graph", "inspect", "history", "--project", reopen_project, "--run", rid)
    assert code == 0 and archive["run_dir"] == str(historical.path) and archive["problems"] == []
    detached = tmp_path / "standalone archive"
    shutil.copytree(historical.path, detached, ignore=shutil.ignore_patterns("store"))
    code, archived = run_cli("graph", "verify", detached, "--project", reopen_project)
    assert code == 0 and archived["problems"] == []
    assert (historical.path / G.RUN_FILE).read_bytes() == before
    (reopened.runs_dir / rid).mkdir()
    for check in (reopened.runs, lambda: reopened.run(rid)):
        with pytest.raises(MomoError) as exc:
            check()
        assert exc.value.code == "run-ambiguous"


@pytest.mark.parametrize("run_id", ["", ".", "..", "../escape", "absolute/path", "\\\\escape", "a:b", "a\n"])
def test_run_selection_rejects_unsafe_id(project, run_id):
    pd = G.create_plan(project, "unsafe")
    with pytest.raises(MomoError) as exc:
        pd.run(run_id)
    assert exc.value.code == "run-id-invalid"


def test_run_storage_rejects_redirects(project, tmp_path):
    cfg = C.resolve(project, ["plans_root=docs/plans"])
    custom = G.create_plan(cfg, "safe")
    default = G.create_plan(project, "safe")
    target = tmp_path / "redirected"
    target.mkdir()
    (project / ".momotron/state").symlink_to(target, target_is_directory=True)
    with pytest.raises(MomoError) as exc:
        custom.runs()
    assert exc.value.code == "state-path-invalid"
    default.runs_dir.mkdir()
    (default.runs_dir / "redirect").symlink_to(target, target_is_directory=True)
    with pytest.raises(MomoError) as exc:
        default.run("redirect")
    assert exc.value.code == "state-path-invalid"
    assert list(target.iterdir()) == []


def test_discovery_orders_allocated_ids_and_keeps_noncanonical_runs(project, run_cli):
    pd = G.create_plan(project, "discovery")
    for rid in ("000-backup", "legacy"):
        run = pd.runs_dir / rid
        run.mkdir(parents=True)
        (run / G.RUN_FILE).write_text(json.dumps({"schema": G.RUN_SCHEMA}))
    assert pd.latest_run_id() == "legacy"

    # Leave only the backup and then add canonical runs across dates and the
    # two-to-three-digit sequence boundary.
    shutil.rmtree(pd.runs_dir / "legacy")
    assert pd.latest_run_id() == "000-backup"
    for rid in ("20261218-999", "20261219-99", "20261219-100"):
        run = pd.runs_dir / rid
        run.mkdir()
        (run / G.RUN_FILE).write_text(json.dumps({"schema": G.RUN_SCHEMA}))
    (pd.runs_dir / "20261220-01").mkdir()  # incomplete run
    code, out = run_cli("graph", "show", pd.path, "--project", project)
    assert code == 0 and out["latest"] == "20261219-100"
    assert {r["run_id"]: r["status"] for r in out["runs"]} == {
        "000-backup": "ready",
        "20261218-999": "ready",
        "20261219-99": "ready",
        "20261219-100": "ready",
        "20261220-01": "unrecognized",
    }


@pytest.mark.parametrize("options", [(), ("--compact",)])
def test_observe_expected_run_without_ready_run(site, project, tmp_path, monkeypatch, run_cli, options):
    from unittest.mock import Mock

    pd = G.create_plan(project, "empty")
    args = ("graph", "observe", pd.path, "--project", project, "--expect-run", "20261219-01", *options)
    code, out = cli(tmp_path, site, *args)
    assert code == 2 and out["error"]["code"] == "no-run"
    (pd.runs_dir / "20261219-01").mkdir(parents=True)
    code, out = cli(tmp_path, site, *args)
    assert code == 2 and out["error"]["code"] == "no-run"

    latest = Mock(return_value=None)
    opened = Mock(side_effect=AssertionError("must not open a store"))
    monkeypatch.setattr(G.PlanDir, "latest_run_id", latest)
    monkeypatch.setattr(G, "open_run_store", opened)
    code, out = run_cli(*args)
    assert code == 2 and out["error"]["code"] == "no-run"
    latest.assert_called_once_with()
    opened.assert_not_called()

    backup = pd.runs_dir / "000-backup"
    backup.mkdir()
    (backup / G.RUN_FILE).write_text(json.dumps({"schema": G.RUN_SCHEMA}))
    code, out = cli(tmp_path, site, *args)
    assert code == 13 and out == {
        "result": "superseded",
        "plan": pd.name,
        "expected_run_id": "20261219-01",
        "actual_run_id": "000-backup",
    }


def test_guidance_snapshot_records_source_identity_revision_and_rationale(
    pim_binding, project, tmp_path, monkeypatch
):
    git = ["git", "-C", str(project), "-c", "user.name=t", "-c", "user.email=t@example.invalid"]
    subprocess.run(["git", "init", "-q", str(project)], check=True)
    (project / "AGENTS.md").write_text("Always record ADRs.\n")
    subprocess.run([*git, "add", "AGENTS.md"], check=True)
    subprocess.run([*git, "commit", "-qm", "guidance"], check=True)
    head = subprocess.run([*git, "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
    pd = G.create_plan(C.resolve(project, ["plans_root=docs/product/v2/plans"]), "guided")
    monkeypatch.chdir(tmp_path)
    (tmp_path / "AGENTS.md").write_text("Different local guidance.\n")
    out = G.start(pd, pim_binding, guidance=[(Path("AGENTS.md"), "project rules for ADR hooks")])
    g = _manifest(pd.runs_dir / out["run_id"])["guidance"]
    assert g == [
        {
            "source": "{{momotron:project}}/AGENTS.md",
            "repository": "{{momotron:project}}",
            "revision": head,
            "sha256": G.sha256_file(project / "AGENTS.md"),
            "rationale": "project rules for ADR hooks",
            "file": "guidance/01-AGENTS.md",
        }
    ]
    assert (pd.runs_dir / out["run_id"] / "inputs" / g[0]["file"]).read_text() == "Always record ADRs.\n"


def test_deep_plan_pins_the_selected_project_process(pim_binding, project, tmp_path, monkeypatch):
    process = project / ".momotron/processes/research"
    process.parent.mkdir(parents=True)
    shutil.copytree(RESEARCH, process)
    definition = process / "process.edn"
    definition.write_text("; selected project override\n" + definition.read_text())
    monkeypatch.chdir(tmp_path)
    cfg = C.resolve(project, ["plans_root=docs/product/v2/plans"])
    pd = G.create_plan(cfg, "pinned", template=PLAN_EDN)
    run = pd.run(G.start(pd, pim_binding)["run_id"])
    manifest = _manifest(run.path)
    pinned = manifest["processes"]["research"]
    assert pinned["source"] == "{{momotron:project}}/.momotron/processes/research"
    assert pinned["files"]["process.edn"] == G.sha256_file(definition)
    assert (run.inputs_dir / pinned["dir"] / "process.edn").read_bytes() == definition.read_bytes()
    assert pd.cache_dir == project / ".momotron/cache"
    other = G.create_plan(C.resolve(tmp_path, ["plans_root=manual/plans"]), "pinned")
    assert other.cache_dir == tmp_path / ".momotron/cache" and other.cache_dir != pd.cache_dir
    assert run.meta["inputs_manifest_sha256"] == G.sha256_file(run.inputs_dir / "manifest.json")
    with G.open_run_store(pim_binding, run) as store:
        assert store.store_identity()["store_id"] == run.meta["store"]["store_uuid"]
        assert pinned["mount_sha256"] in next(
            item["digests"] for item in store.graph_mounts()["mounts"] if item["name"] == "research"
        )


def test_manifest_records_user_and_skill_processes_without_absolute_paths(
    pim_binding, project, tmp_path, monkeypatch
):
    home = tmp_path / "manifest-test-home"
    user = home / "config" / "momotron"
    (user / "processes").mkdir(parents=True)
    shutil.copytree(RESEARCH, user / "processes" / "research")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / "config"))
    cfg = C.resolve(project)
    assert cfg.processes["research"].tier == "user"

    pd = G.create_plan(project, "research", template=PLAN_EDN)
    run = pd.run(G.start(pd, pim_binding, cfg=cfg)["run_id"])
    m = _manifest(run.path)
    assert "binding_file" not in m["tools"]["pim"]
    assert m["processes"]["research"]["source"] == "{{momotron:home}}/config/momotron/processes/research"
    assert all(
        m["processes"][pid]["source"] == f"{{{{momotron:skill}}}}/graph/processes/{pid}"
        for pid in G.BUNDLED_PROCESSES
    )
    manifest = json.dumps(m)
    assert all(name not in manifest for name in (project.name, home.name, str(SKILL)))


@pytest.mark.parametrize(
    ("absolute", "expected"),
    [
        ("/tmp/test/project/run/a", "{{momotron:run}}/a"),
        ("/tmp/test/project", "{{momotron:project}}"),
        ("/tmp/test/project-sibling/a", "/tmp/test/project-sibling/a"),
        ("/elsewhere/a", "/elsewhere/a"),
        ("/root/child", "{{momotron:home}}/child"),
        ("/root", "/root"),
        ("/rooted/child", "/rooted/child"),
    ],
)
def test_record_path_and_expand_paths(absolute, expected):
    bases = {"project": "/tmp/test/project", "run": "/tmp/test/project/run", "home": "/root"}
    assert paths.record_path(absolute, bases) == expected
    assert paths.expand_paths(expected, bases) == absolute
    assert paths.record_path("/outside/file", {"home": "/"}) == "/outside/file"
    assert paths.record_path("/", {"home": "/"}) == "/"
    assert paths.expand_paths("{attempt} {{momotron:unknown}}", bases) == "{attempt} {{momotron:unknown}}"


def test_graph_binding_reports_the_installed_release_from_config_pim_site(site, tmp_path, pim_binding):
    """The supported mechanism: config `pim.site` names the installed release (no env var)."""
    xdg = tmp_path / "xdg" / "momotron"
    xdg.mkdir(parents=True)
    (xdg / "config.json").write_text(json.dumps({"schema_version": 1, "pim": {"site": str(site)}}))
    caps = pim_binding.capabilities()
    for verb in (("graph", "binding"), ("pim", "binding")):
        code, out = cli(tmp_path, None, *verb, "--project", tmp_path)
        assert code == 0, out
        assert Path(out["file"]).resolve().is_relative_to(site) and out["site"] == str(site)
        assert out["contract"] == caps["contract"] and out["manifest_sha256"] == caps["sha256"]
        assert out["source_revision"] == caps["build"]["source_revision"]
    assert out.get("supported") is None  # only `graph binding` judges runtime support
    code, out = cli(tmp_path, None, "graph", "binding", "--project", tmp_path)
    assert out["supported"] is True


def _mark_schema_v1(store: Path, run_dir: Path) -> None:
    """Make a run look as if an older pim created it: an older native store schema, and another
    pim build recorded in run.json."""
    marker = store / "native" / "pim-store.json"
    doc = json.loads(marker.read_text())
    doc["schema_version"] -= 1
    marker.write_text(json.dumps(doc))
    meta = json.loads((run_dir / G.RUN_FILE).read_text())
    meta["pim"].update(manifest_sha256="0" * 64, source_revision="1" * 40)
    (run_dir / G.RUN_FILE).write_text(json.dumps(meta))


def test_a_store_of_an_older_schema_is_refused_with_the_rebuild_command_then_rebuilt(pim_binding, project):
    pd = G.create_plan(project, "old-schema")
    out = G.start(pd, pim_binding, backend="ladybug")
    run_dir = pd.runs_dir / out["run_id"]
    store = run_dir / "store"
    _mark_schema_v1(store, run_dir)
    with pytest.raises(MomoError) as ei:
        G.resume(pd, pim_binding)
    err = ei.value
    assert err.code == "store-rebuild-required"
    assert err.detail["remedy"] == f"momotron graph rebuild old-schema --run {out['run_id']}"
    assert err.detail["store"] == str(store) and err.detail["pim"]["code"] == "rebuild_required"
    drift = err.detail["binding_drift"]
    assert drift["recorded"]["source_revision"] == "1" * 40
    assert drift["current"]["manifest_sha256"] == pim_binding.capabilities()["sha256"]
    assert G.owner_status(pim_binding, store)["state"] != "running"

    rep = G.rebuild_store(pd, pim_binding)
    assert rep["run_id"] == out["run_id"] and rep["rebuild"]["journal_modified"] is False
    assert Path(rep["rebuild"]["preserved"]).is_dir()  # pim keeps the previous native files
    again = G.resume(pd, pim_binding)
    assert again["store"]["store_uuid"] == out["store"]["store_uuid"]
    assert [r["alias"] for r in again["ready"]] == [r["alias"] for r in out["ready"]]


def test_rebuild_refuses_a_store_whose_owner_is_running(pim_binding, project):
    pd = G.create_plan(project, "busy")
    out = G.start(pd, pim_binding, backend="ladybug")
    store = pd.runs_dir / out["run_id"] / "store"
    with G.open_store(pim_binding, pd, store), pytest.raises(MomoError) as ei:
        G.rebuild_store(pd, pim_binding)
    assert ei.value.code == "store-owner-running"
    assert G.binding_drift(pim_binding, store.parent) is None  # same build as recorded


# ------------------------------------------------------------- clause: store backends


def _project_config(project: Path, **pim) -> None:
    d = project / ".momotron"
    d.mkdir(exist_ok=True)
    (d / "config.json").write_text(json.dumps({"schema_version": 1, "pim": pim}))


def test_an_edn_run_keeps_its_store_in_one_file_and_starts_no_owner(pim_binding, site, project, tmp_path):
    _project_config(project, store="edn")
    scope = str(tmp_path.resolve())
    code, _ = cli(tmp_path, site, "graph", "new", "filed", "--project", project)
    assert code == 0
    code, out = cli(tmp_path, site, "graph", "start", "filed", "--project", project)
    assert code == 0, out
    rid, uuid = out["run_id"], out["store"]["store_uuid"]
    assert out["store"]["dsn"] == f"edn:run/{rid}/store/store.edn" and out["store"]["backend"] == "edn"
    store = Path(out["store"]["path"])
    assert store == (project / ".momotron/plans/filed/run" / rid / "store").resolve()
    assert sorted(p.name for p in store.iterdir()) == ["store.edn", "store.edn.lock"]
    header = (store / "store.edn").read_text().splitlines()[0]
    assert ":format :pim/store " in header and f':id "{uuid}"' in header
    assert _owners(scope) == []  # nothing serves an EDN store
    meta = json.loads((store.parent / "run.json").read_text())
    assert meta["store"] == {"dsn": f"edn:run/{rid}/store/store.edn", "store_uuid": uuid}

    # every other verb takes the backend from run.json, whatever the config now says
    _project_config(project, store="ladybug")
    code, re = cli(tmp_path, site, "graph", "resume", "filed", "--project", project)
    assert code == 0, re
    assert (re["run_id"], re["store"]["store_uuid"], re["store"]["backend"]) == (rid, uuid, "edn")
    assert [r["alias"] for r in re["ready"]] == [r["alias"] for r in out["ready"]] == ["delivery", "design"]
    assert _owners(scope) == []

    # ... while start and rerun take it from config: the rerun is a Ladybug run beside the EDN one
    code, rr = cli(tmp_path, site, "graph", "rerun", "filed", "--project", project)
    assert code == 0, rr
    assert rr["store"]["dsn"] == f"ladybug:run/{rr['run_id']}/store" and rr["store"]["backend"] == "ladybug"
    assert rr["rerun_of"]["store_uuid"] == uuid
    assert Path(rr["store"]["path"], "native").is_dir()

    # the same identity check as on Ladybug: a store that is not the recorded one is refused
    meta["store"]["store_uuid"] = "00000000-0000-0000-0000-000000000000"
    (store.parent / "run.json").write_text(json.dumps(meta))
    code, bad = cli(tmp_path, site, "graph", "resume", "filed", "--run", rid, "--project", project)
    assert code == 2 and bad["error"]["code"] == "store-identity-mismatch"


def test_the_backend_of_a_new_run_comes_from_config_and_defaults(pim_binding, project):
    assert G.store_backend(None) == G.store_backend({"pim": {}}) == G.DEFAULT_STORE_BACKEND == "edn"
    assert G.store_backend({"pim": {"store": "edn"}}) == "edn"
    with pytest.raises(MomoError) as ei:
        G.store_backend({"pim": {"store": "sqlite"}})
    assert ei.value.code == "config-invalid"
    pd = G.create_plan(project, "chosen")
    out = G.start(pd, pim_binding, backend="edn")
    run = pd.run(out["run_id"])
    assert run.backend == "edn" and run.store_dir == pd.runs_dir / out["run_id"] / "store"
    assert G.backend_at(run.store_dir) == "edn"
    assert pd.resolve("edn:runs/x/store/store.edn") == pd.path / "runs/x/store/store.edn"
    with pytest.raises(MomoError) as ei:
        G.dsn_backend("sqlite:runs/x/store")
    assert ei.value.code == "dsn-unsupported"


@pytest.mark.parametrize("value, ok", [("edn", True), ("ladybug", True), ("sqlite", False)])
def test_both_config_schemas_accept_pim_store(tmp_path, site, value, ok):
    project = tmp_path / "proj"
    project.mkdir()
    _project_config(project, store=value)
    code, out = cli(tmp_path, site, "graph", "list", "--project", project)
    assert (code == 0) is ok, out
    if not ok:
        assert "pim.store" in out["error"]["message"]
    exported = json.loads((SKILL / "schemas" / "config.schema.json").read_text())
    assert exported["properties"]["pim"]["properties"]["store"] == {"enum": list(G.STORE_BACKENDS)}


def test_a_store_error_while_constructing_a_handle_is_reported_like_one_from_a_call(
    pim_binding, project, monkeypatch
):
    pd = G.create_plan(project, "handles")
    out = G.start(pd, pim_binding, backend="edn")
    run = pd.run(out["run_id"])
    try:
        pim_binding.Pim(f"edn:{run.store_dir}/absent.edn", None).graph_mounts()
    except pim_binding.PimError as e:
        refusal = e
    else:  # pragma: no cover - a missing store file is always refused
        raise AssertionError("pim opened a store file that does not exist")

    class refuse(pim_binding.Pim):  # keeps the binding features the gate checks for
        def __init__(self, *args, **kwargs):
            raise refusal

    with G.open_run_store(pim_binding, run) as store:
        monkeypatch.setattr(pim_binding, "Pim", refuse)
        with pytest.raises(MomoError) as ei:
            G.ns_handle(pim_binding, store, pd, run.meta["plan"]["namespace"])
        assert ei.value.code == "pim-not-found" and ei.value.detail["pim"]["code"] == "not_found"
    monkeypatch.undo()
    with pytest.raises(MomoError) as ei:  # … and while opening the store itself
        monkeypatch.setattr(pim_binding, "Pim", refuse)
        with G.open_run_store(pim_binding, run):
            pass
    assert ei.value.code == "pim-not-found"


# ---------------------------------------------- clause: EDN store defects and lock contention


def _refusing(pim, *errors):
    """A call that raises each pim error in turn, then answers."""
    queue = [pim.PimError(code, f"{code}: simulated") for code in errors]

    def call(_wait_ms):
        if queue:
            raise queue.pop(0)
        return "answered"

    return call


def test_only_a_lock_timeout_is_retried_and_store_errors_have_their_own_codes(pim_binding, monkeypatch):
    f = Path("/runs/1/store/store.edn")
    monkeypatch.setenv("MOMOTRON_STORE_BUSY_BUDGET_MS", "400")
    monkeypatch.setattr(PB, "PIM_LOCK_WAIT_MS", 100)
    assert (
        PB.edn_call(pim_binding, f, "node-list", _refusing(pim_binding, "db_busy", "db_busy")) == "answered"
    )

    began = time.monotonic()
    always_busy = _refusing(pim_binding, *["db_busy"] * 10_000)
    with pytest.raises(MomoError) as ei:
        PB.edn_call(pim_binding, f, "node-create", always_busy)
    assert ei.value.code == "store-busy" and ei.value.detail["store"] == str(f)
    assert 0.2 <= time.monotonic() - began < 0.7
    assert 200 <= ei.value.detail["waited_ms"] < 700

    with pytest.raises(MomoError) as ei:
        PB.edn_call(pim_binding, f, "node-list", _refusing(pim_binding, "wal_error"), plan="demo")
    assert ei.value.code == "store-defective" and str(f) in ei.value.message
    assert ei.value.detail["remedy"] == "momotron graph rerun demo"

    unknown = _refusing(pim_binding, "io_error", "db_busy")
    with pytest.raises(MomoError) as ei:
        PB.edn_call(pim_binding, f, "run-claim", unknown)
    assert ei.value.code == "store-write-unknown"
    with pytest.raises(pim_binding.PimError):  # not retried: the next refusal is still queued
        unknown(100)
    with pytest.raises(pim_binding.PimError) as raw:  # a read that fails wrote nothing
        PB.edn_call(pim_binding, f, "node-list", _refusing(pim_binding, "io_error"), writes=False)
    assert raw.value.code == "io_error"
    with pytest.raises(pim_binding.PimError):  # any other refusal is the caller's to report
        PB.edn_call(pim_binding, f, "node-show", _refusing(pim_binding, "not_found"))

    assert PB._writes("run", ("run", {"op": "claim"})) and not PB._writes("run", ("run", {"op": "show"}))
    assert not PB._writes("builtin", ("readiness", {})) and PB._writes("node_close", ())


def test_binding_transfers_use_run_store_error_handling(pim_binding, monkeypatch, tmp_path):
    from momotron_lib import graph_record as R

    calls = []

    def transfer(dsn, *, store, lock_timeout_ms=None):
        calls.append((dsn, store, lock_timeout_ms))
        error = replies.pop(0)
        if error is not None:
            raise pim_binding.PimError(error, f"{error}: simulated")
        return {"head": "h"}

    monkeypatch.setattr(pim_binding, "graph_export", transfer)
    monkeypatch.setattr(pim_binding, "graph_fork", transfer)
    monkeypatch.setenv("MOMOTRON_STORE_BUSY_BUDGET_MS", "300")
    monkeypatch.setattr(PB, "PIM_LOCK_WAIT_MS", 100)
    path = tmp_path / "export here.edn"
    store = tmp_path / "store"
    replies = ["db_busy", None]
    assert R._transfer(pim_binding, "export", path, "edn", store, "demo") == {"head": "h"}
    assert calls == [(R.file_dsn(path), G.BACKENDS["edn"].uri(store), 100)] * 2
    for op, error, expected in (
        ("export", "wal_error", "store-defective"),
        ("fork", "io_error", "store-write-unknown"),
        ("export", "not_found", "pim-not-found"),
    ):
        replies = [error]
        with pytest.raises(MomoError) as ei:
            R._transfer(pim_binding, op, path, "edn", store, "demo")
        assert ei.value.code == expected
    replies = ["db_busy"]
    with pytest.raises(MomoError) as ei:
        R._transfer(pim_binding, "export", path, "ladybug", store, "demo")
    assert ei.value.code == "pim-db-busy" and calls[-1][-1] is None


def test_library_leaves_the_pim_lock_environment_alone():
    library = Path(PB.__file__).parent
    found = [p.name for p in library.glob("*.py") if "PIM_EDN_LOCK_TIMEOUT_MS" in p.read_text()]
    assert not found


def test_a_defective_edn_store_is_reported_with_its_file_and_is_not_repaired(pim_binding, project):
    pd = G.create_plan(project, "broken")
    out = G.start(pd, pim_binding, backend="edn")
    f = pd.runs_dir / out["run_id"] / "store" / "store.edn"
    good = f.read_bytes()
    f.write_bytes(good + b"(this line is not a pim form\n")
    damaged = f.read_bytes()
    with pytest.raises(MomoError) as ei:
        G.resume(pd, pim_binding)
    err = ei.value
    assert err.code == "store-defective" and err.detail["store"] == str(f)
    assert err.detail["pim"]["code"] == "wal_error" and err.detail["remedy"] == "momotron graph rerun broken"
    assert f.read_bytes() == damaged  # nothing was dropped or repaired
    f.write_bytes(b"not a store header\n" + good)
    with pytest.raises(MomoError) as ei:
        G.resume(pd, pim_binding)
    assert ei.value.code == "store-defective"
    assert ei.value.detail["store"] == str(f) and ei.value.detail["remedy"] == "momotron graph rerun broken"
    f.write_bytes(good)
    assert G.resume(pd, pim_binding)["store"]["store_uuid"] == out["store"]["store_uuid"]

    with pytest.raises(MomoError) as ei:  # rebuild is a Ladybug operation
        G.rebuild_store(pd, pim_binding)
    assert ei.value.code == "rebuild-not-applicable" and ei.value.detail["backend"] == "edn"


WRITER = """
import json, sys
sys.path.insert(0, sys.argv[1])
from pathlib import Path
from momotron_lib import graph_layout as G
from momotron_lib.errors import MomoError
pd, name, n = G.PlanDir(Path(sys.argv[2])), sys.argv[3], int(sys.argv[4])
pim, run, done, busy = G.binding(None), None, 0, 0
run = pd.run()
with G.open_run_store(pim, run) as store:
    h = G.ns_handle(pim, store, pd, run.meta["plan"]["namespace"])
    for i in range(n):
        try:
            h.node_create({"kind": "task", "label": ["writer:" + name], "prop": ['title="%s-%d"' % (name, i)]})
            done += 1
        except MomoError as e:
            if e.code != "store-busy":
                raise
            busy += 1
print(json.dumps({"done": done, "busy": busy}))
"""


def test_two_writers_and_a_reader_share_one_edn_run_store(pim_binding, site, project, tmp_path):
    pd = G.create_plan(project, "shared")
    out = G.start(pd, pim_binding, backend="edn")
    run = pd.run(out["run_id"])
    argv = [sys.executable, "-c", WRITER, str(SKILL / "scripts"), str(pd.path)]
    writers = [
        subprocess.Popen([*argv, name, "25"], stdout=subprocess.PIPE, text=True, env=_env(tmp_path, site))
        for name in ("a", "b")
    ]
    counts = []
    with G.open_run_store(pim_binding, run) as store:
        h = G.ns_handle(pim_binding, store, pd, run.meta["plan"]["namespace"])

        def written() -> int:
            nodes = [n for n in h.node_list()["nodes"] if any(lb.startswith("writer:") for lb in n["labels"])]
            assert all(n["props"]["title"] for n in nodes)  # a committed view: no half-written node
            return len(nodes)

        while any(w.poll() is None for w in writers):
            counts.append(written())
        reports = [json.loads(w.communicate(timeout=120)[0]) for w in writers]
        assert [w.returncode for w in writers] == [0, 0]
        assert counts == sorted(counts)  # a reader never sees a command disappear
        # every writer finished each write or was told the store was busy; nothing committed is lost
        assert all(r["done"] + r["busy"] == 25 for r in reports), reports
        assert written() == sum(r["done"] for r in reports) and written() > 0
    assert _owners(str(tmp_path.resolve())) == []


# ------------------------------------------------- clause: the gate for each store backend


def _no_edn_runs(manifest: dict, edn: dict | None) -> dict:
    """The manifest of a pim release that serves this runtime's contract and capabilities but has
    no EDN backend (7988e2b) or one that cannot export its graph (07279d4)."""
    m = json.loads(json.dumps(manifest))
    if edn is None:
        m["backends"].pop("edn", None)
    else:
        m["backends"]["edn"] = edn
    return m


@pytest.mark.parametrize(
    "edn",
    [None, {"uri": "edn:PATH", "writable": True, "owner": False, "runs": True, "graph_export": False}],
    ids=["no-edn-backend", "edn-without-export"],
)
def test_edn_runs_need_the_edn_backend_and_ladybug_runs_do_not(pim_binding, project, monkeypatch, edn):
    pd = G.create_plan(project, "gated-edn")
    out = G.start(pd, pim_binding, backend="edn")
    store_file = pd.runs_dir / out["run_id"] / "store" / "store.edn"
    real = pim_binding.capabilities()
    assert G.binding_report(None)["stores"] == {"edn": True, "ladybug": True}
    assert G.run_backend(pim_binding, pd.runs_dir / out["run_id"]) == "edn"

    old = _no_edn_runs(real, edn)
    monkeypatch.setattr(pim_binding, "capabilities", lambda **kw: old)
    report = G.binding_report(None)
    assert report["supported"] is True and report["stores"] == {"edn": False, "ladybug": True}

    # every verb that opens the EDN run store is refused before the store is opened
    def opened(*a, **kw):
        raise AssertionError("the store was opened")

    monkeypatch.setattr(G.PB, "store_handle", opened)
    before = (store_file.read_bytes(), sorted(p.name for p in store_file.parent.iterdir()))
    for verb in (lambda: G.resume(pd, pim_binding), lambda: G.open_run_store(pim_binding, pd.run())):
        with pytest.raises(MomoError) as ei:
            verb()
        assert ei.value.code == "pim-capabilities-unsupported"
        (problem,) = ei.value.detail["missing"]
        assert problem["backend"] == "edn" and problem["problem"] == "backend-unsupported"
        assert problem["required"] == {"writable": True, "runs": True, "graph_export": True}
        assert problem["observed"] == (
            None if edn is None else {"writable": True, "runs": True, "graph_export": False}
        )
        assert "pim.store" not in ei.value.message  # an existing run cannot change its backend
    assert before == (store_file.read_bytes(), sorted(p.name for p in store_file.parent.iterdir()))

    # a new EDN run is refused before anything is created, and the refusal names the alternative
    fresh = G.create_plan(project, "gated-new")
    with pytest.raises(MomoError) as ei:
        G.start(fresh, pim_binding, backend="edn")
    assert ei.value.code == "pim-capabilities-unsupported" and fresh.runs() == []
    assert not fresh.runs_dir.exists() or list(fresh.runs_dir.iterdir()) == []
    assert "backends.edn" in ei.value.message and 'pim.store to "ladybug"' in ei.value.message
    assert ei.value.detail["required"]["backends"] == {
        "edn": {"writable": True, "runs": True, "graph_export": True}
    }

    # the same binding still starts and opens Ladybug runs
    monkeypatch.undo()
    monkeypatch.setattr(pim_binding, "capabilities", lambda **kw: old)
    started = G.start(fresh, pim_binding, backend="ladybug")
    again = G.resume(fresh, pim_binding)
    assert (
        again["store"]["store_uuid"] == started["store"]["store_uuid"]
        and again["store"]["backend"] == "ladybug"
    )


def test_graph_binding_reports_the_store_backends_of_the_installed_release(site, tmp_path):
    code, out = cli(tmp_path, site, "graph", "binding", "--project", tmp_path)
    assert code == 0 and out["supported"] is True and out["stores"] == {"edn": True, "ladybug": True}


# ------------------------------------------------------- clause: owners belong to Ladybug


def test_a_ladybug_run_is_served_by_an_owner_only_while_it_is_open(pim_binding, project, tmp_path):
    pd = G.create_plan(project, "owned")
    out = G.start(pd, pim_binding, backend="ladybug")
    run = pd.run(out["run_id"])
    scope = str(tmp_path.resolve())
    assert run.backend == "ladybug" and (run.store_dir / "native").is_dir() and _owners(scope) == []
    with G.open_run_store(pim_binding, run):
        assert G.owner_status(pim_binding, run.store_dir)["state"] == "running"
        assert len(_owners(scope)) == 1
        with G.open_run_store(pim_binding, run):  # a second opener leaves the running owner alone
            pass
        assert G.owner_status(pim_binding, run.store_dir)["state"] == "running"
    assert G.owner_status(pim_binding, run.store_dir)["state"] != "running" and _owners(scope) == []
    assert G.owner_status(pim_binding, run.store_dir)["store_uuid"] == out["store"]["store_uuid"]


def test_the_owner_entry_points_refuse_an_edn_run(pim_binding, project, tmp_path):
    pd = G.create_plan(project, "ownerless")
    out = G.start(pd, pim_binding)  # the default backend
    run = pd.run(out["run_id"])
    assert run.backend == "edn"
    for entry in (G.owner_status, G.owner_stop, G.serve_owner):
        with pytest.raises(MomoError) as ei:
            entry(pim_binding, run.store_dir)
        assert ei.value.code == "owner-not-applicable" and ei.value.detail["store"] == str(run.store_dir)
    with G.open_run_store(pim_binding, run) as store:
        assert store.graph_mounts()["mounts"]
        assert _owners(str(tmp_path.resolve())) == []  # nothing serves the store while it is open
    assert sorted(p.name for p in run.store_dir.iterdir()) == ["store.edn", "store.edn.lock"]
