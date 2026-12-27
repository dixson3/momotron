# Copyright (c) 2026 James Dixson (dixson3). MIT License.
"""Exercise sync only through the public command boundary and disposable real PIM stores."""

import hashlib
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from momotron_lib import skill_root
from test_graph_layout import ENTRY, _env
from test_graph_planning import AGENTS, _run
from test_graph_tools import workspace as adr_workspace  # noqa: F401
from test_okf_portability import install

from tests.test_okf_env import CACHE

pytestmark = [pytest.mark.pim, pytest.mark.slow, pytest.mark.req("REQ-MOMO-020")]
EXAMPLE = skill_root() / "graph/examples/okf-sync"
FINISH = "okf-sync#sync/finish"


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def inventory(base):
    return {p.relative_to(base).as_posix(): sha(p) for p in sorted(base.rglob("*")) if p.is_file()}


class Session:
    def __init__(self, base, pim, mode="", ws=None, plan=None):
        self.base = base
        self.home = base / "home"
        self.home.mkdir(parents=True)
        install(self.home, mode)
        self.project = base / "project"
        self.project.mkdir()
        self.example = EXAMPLE
        self.ws = ws or shutil.copytree(self.example / "workspace", base / "checkout")
        self.bundle = self.ws / "bundle"
        self.env = _env(base, Path(pim.__file__).resolve().parents[1])
        self.env.update(
            HOME=str(self.home),
            UV_CACHE_DIR=str(CACHE),
            UV_OFFLINE="1",
            UV_PYTHON_DOWNLOADS="never",
            TZ="UTC",
        )
        with pytest.MonkeyPatch.context() as patch:
            patch.setenv("HOME", str(self.home))
            self.run = _run(pim, self.project, plan or (EXAMPLE / "plan.edn").read_text())
        self.root = self.run.path
        self.plan = self.run.plan.path
        ready = self.cli("plan-next", codes=(10,))
        for _ in range(12):
            answer = AGENTS[ready["kind"]](ready["packet"])
            self.cli("plan-submit", "--attempt", ready["attempt"], "--result", self.packet(answer))
            ready = self.cli("plan-next", codes=(0, 10, 11, 12))
            if ready.get("state") == "validated":
                return
        pytest.fail("planner failed to validate")

    def packet(self, data):
        f = self.base / "reply.json"
        f.write_text(json.dumps(data))
        return f

    def cli(self, verb, *args, codes=(0,), env=None, archive=None, inject=None):
        target = [archive] if archive else [self.plan, "--run", self.run.run_id, "--project", self.project]
        if verb in {"controller-step", "okf-context", "publish", "close", "worker-reply", "observe"}:
            args = ("--workspace", self.ws, *args)
        exe = [sys.executable, ENTRY]
        if inject:
            exe = [sys.executable, "-c", INJECT, str(ENTRY), inject]
        out = subprocess.run(
            [*exe, "graph", verb, *target, *args],
            env={**self.env, **(env or {})},
            capture_output=True,
            cwd=self.base,
            text=True,
            timeout=120,
        )
        assert out.returncode in codes, (verb, out.returncode, out.stdout[-800:], out.stderr[-330:])
        if not out.stdout.strip():
            return {}
        return json.loads(out.stdout)

    def compare(self, variant="update", *, launch=None):
        state = launch() if launch else self.cli("controller-step", codes=(0, 10, 11, 12))
        attempt = state["foreground"]["attempt"]
        assert self.cli("observe", codes=(0, 10, 11, 12))["foreground"]["attempt"] == attempt
        view = self.cli("okf-context", "--attempt", attempt)
        doc = json.loads((self.example / "proposal.json").read_bytes())
        doc.update(
            scope_sha256=view["scope_sha256"],
            destination_binding_sha256=view["destination_binding_sha256"],
            compared_paths=[dict(path=r["path"], sha256=r["sha256"]) for r in view["comparison"]],
            evidence=[dict(id=r["id"], sha256=r["sha256"]) for r in view["sources"]],
        )
        edit = doc["proposed_changes"][0]
        before = self.bundle / "change.md"
        edit["base_sha256"] = sha(before)
        if variant == "later":
            edit["claim"] = "The replacement definition takes effect next month."
        if variant == "no-change":
            doc.update(route="no-change", proposed_changes=[], rationale="The selected statement is covered.")
        elif variant == "retire":
            edit.update(intent="retire", claim="The old concept was withdrawn.")
        elif variant == "format":
            edit.update(intent="formatting", claim="The original [claim](index.md).")
        self.cli(
            "worker-reply",
            "--attempt",
            attempt,
            "--result",
            self.packet(dict(status="succeeded", summary="Reviewed", outputs=doc)),
        )
        if launch:
            return launch()
        return self.cli("controller-step", codes=(2,) if variant == "validation" else (0, 10, 11, 12))

    def approve(self, state, choice="approve"):
        iv = state["interventions"][0]
        self.cli(
            "answer",
            "--request",
            iv["request_id"],
            "--generation",
            str(iv["generation"]),
            "--choice",
            choice,
            "--actor",
            "operator-2",
        )
        return iv

    def step(self, **kw):
        return self.cli("controller-step", codes=(0, 10, 11, 12), **kw)

    def finish(self, state=None):
        for _ in range(8):
            if state is None:
                state = self.step()
            if state["result"] == "completed":
                return state
            decision = state["decision"]
            assert decision["action"] == "close", decision
            self.cli("close", "--owner", decision["owner"])
            state = None
        pytest.fail("owners never reached completed")

    def receipt(self):
        (only,) = (self.root / "artifacts/okf-sync").glob("*.receipt.json")
        record = json.loads(only.read_bytes())
        assert only.stem == record["owner"]["operation"] + ".receipt"
        return only, record

    def archive(self):
        self.cli("publish", "--refuse-drift")
        offline = self.base / "offline"
        shutil.copytree(self.root, offline, ignore=shutil.ignore_patterns("store"))
        assert self.cli("verify", archive=offline)["problems"] == []
        return offline

    def crash(self, point):
        if point in {"first", "last"}:
            self.cli("controller-step", codes=(71,), inject=point)
        else:
            self.cli("controller-step", codes=(70,), env={"MOMOTRON_EXEC_CRASH": point + ":finish"})
        attempts = [
            a
            for a in (self.root / "attempts").iterdir()
            if (a / "packet.json").is_file()
            and json.loads((a / "packet.json").read_bytes()).get("element") == FINISH
        ]
        if point == "after-claim":
            assert not attempts
            return None
        (one,) = attempts
        return one


# Run the unmodified CLI in a fresh interpreter. The only injected behavior is
# abrupt process death at a real fsync boundary, with no exception unwinding.
INJECT = """
import sys,os,runpy,stat
entry,point=sys.argv[1:3]
sys.path.insert(0,os.path.dirname(entry))
sys.argv=[entry,*sys.argv[3:]]
from momotron_lib import okf_finish as finish
original=finish.Installation.evidence
sync=os.fsync
def interrupt(self,approval):
    if point=='last':os._exit(71)
    return original(self,approval)
def flush(fd):
    sync(fd)
    if point=='first' and stat.S_ISDIR(os.fstat(fd).st_mode):
        names=os.listdir(fd)
        if finish.INTENT in names and 'change.md' in names and not any(n.startswith('.okf-') and n!=finish.INTENT for n in names):
            if b'The revised claim is supported.' in finish.checked_file(fd,'change.md')[0]:
                os._exit(71)
finish.Installation.evidence=interrupt
os.fsync=flush
runpy.run_path(entry,run_name='__main__')
"""


def reviewed(s):
    before = inventory(s.bundle)
    state = s.compare()
    assert inventory(s.bundle) == before
    iv = s.approve(state)
    report = json.loads((s.root / iv["report_path"]).read_bytes())
    staged = s.root / report["manifest_path"]
    assert sha(staged) == report["staged_manifest_sha256"]
    assert report["diff"] in (s.root / iv["review_path"]).read_text()
    binding = iv["okf_binding"]
    assert sha(s.root / iv["report_path"]) == binding["report_sha256"]
    assert sha(s.root / iv["review_path"]) == binding["review_sha256"]
    assert binding["scope_sha256"] == report["scope_sha256"]
    assert binding["destination_binding_sha256"] == report["destination_binding_sha256"]
    return json.loads(staged.read_bytes())


def check_update(s, doc):
    receipt, proof = s.receipt()
    assert proof["membership"] == doc["after"]
    assert proof["changes"] == doc["changes"]
    assert proof["order"][-1] == "log.md" and proof["approval"]["request_id"]
    assert proof["artifacts"] == {"bundle/" + r["path"]: sha(s.bundle / r["path"]) for r in doc["changes"]}
    for row in doc["changes"]:
        assert sha(s.bundle / row["path"]) == row["after_sha256"]
        original = s.example / "workspace/bundle" / row["path"]
        if original.exists():
            assert row["before_sha256"] == sha(original)
    assert not (s.bundle / ".okf-sync-intent").exists()
    assert "Human notes before the definition." in (s.bundle / "change.md").read_text()
    assert "historical" in (s.bundle / "change.md").read_text()
    assert "preserve: 'literal # content'" in (s.bundle / "change.md").read_text()
    assert (
        (s.bundle / "index.md")
        .read_bytes()
        .startswith((s.example / "workspace/bundle/index.md").read_bytes())
    )
    assert sha(s.bundle / "notes.txt") == sha(s.example / "workspace/bundle/notes.txt")
    assert doc["trust"][0]["verified_before_change"] and doc["trust"][0]["trust"] == "unverified"
    return receipt


def archived_plans():
    # Ignore live attempts and ephemeral test stores. Compare every tracked legacy plan.
    root = Path(__file__).resolve().parents[1]
    if not (root / ".git").exists():
        return {}
    files = (
        subprocess.check_output(
            ["git", "ls-files", "-z", "--", ".momotron/plans/*.yaml", ".momotron/plans/*.yml"], cwd=root
        )
        .decode()
        .split("\0")
    )
    return {name: sha(root / name) for name in files if name}


def test_cli(tmp_path, pim_binding, request):
    before = archived_plans()
    checkout = request.getfixturevalue("adr_workspace")
    shutil.copytree(EXAMPLE / "workspace", checkout, dirs_exist_ok=True)
    docs = checkout / "docs"
    (docs / "index.md").write_text("# Documentation\n\n[Decisions](adr/README.md)\n")
    sentinel = b"UNSELECTED-ADR-NOTES-50019"
    (docs / "operator.txt").write_bytes(sentinel)
    outside = inventory(docs)
    run = Session(tmp_path, pim_binding, ws=checkout)
    doc = reviewed(run)
    run.finish()
    receipt = check_update(run, doc)
    archive = run.archive()
    assert archived_plans() == before
    assert inventory(docs) == outside
    assert not (archive / "artifacts/workspace/docs").exists()
    for root in (archive / "artifacts", archive / "attempts", archive / "controller"):
        for entry in root.rglob("*"):
            if entry.is_file():
                assert sentinel not in entry.read_bytes(), entry.relative_to(archive)
    assert sha(archive / receipt.relative_to(run.root)) == sha(receipt)
    changed = json.loads(receipt.read_bytes())["artifacts"]
    for path, data in inventory(run.bundle).items():
        if "bundle/" + path in changed:
            assert sha(archive / "artifacts/workspace/bundle" / path) == data
    copied = archive / receipt.relative_to(run.root)
    raw = copied.read_bytes()
    copied.write_bytes(raw + b" ")
    assert run.cli("verify", archive=archive, codes=(2,))["error"]["detail"]["problems"]
    copied.write_bytes(raw)
    assert not run.cli("verify", archive=archive)["problems"]
    archived = inventory(archive / "artifacts")
    snapshot = archive / "artifacts/workspace/bundle/change.md"
    original = snapshot.read_bytes()
    snapshot.write_bytes(original + b"untested")
    assert run.cli("verify", archive=archive, codes=(2,))["error"]["detail"]["problems"]
    snapshot.write_bytes(original)
    assert not run.cli("verify", archive=archive)["problems"]
    assert inventory(archive / "artifacts") == archived
    assert inventory(run.root / "artifacts") == archived


def history(s):
    attempts = []
    for f in (s.root / "attempts").glob("*/packet.json"):
        if json.loads(f.read_bytes()).get("element") == FINISH:
            attempts.append(f.parent)
    return attempts


@pytest.mark.parametrize("point", ["after-claim", "first", "last", "before-submit", "after-submit"])
def test_process_restart(tmp_path, pim_binding, point):
    s = Session(tmp_path, pim_binding)
    doc = reviewed(s)
    attempt = s.crash(point)
    original = inventory(s.bundle)
    saved = inventory(s.root / "artifacts/okf-sync")
    if point == "first":
        assert (s.bundle / "change.md").read_bytes() != (EXAMPLE / "workspace/bundle/change.md").read_bytes()
        assert not (s.bundle / "log.md").exists()
    if point in {"first", "last"}:
        assert (s.bundle / ".okf-sync-intent").exists()
        assert not list((s.root / "artifacts/okf-sync").glob("*.receipt.json"))
    pending = attempt / "pending.json" if attempt else None
    before = sha(pending) if pending and pending.exists() else None
    s.cli("resume")
    s.finish()
    (only,) = history(s)
    if attempt:
        assert attempt == only
    proof = check_update(s, doc)
    payload = json.loads((only / "pending.json").read_bytes())
    assert payload["attempt"] == only.name
    assert payload["result"]["operation_key"] == proof.name.split(".")[0]
    assert payload["outputs"]["receipt_sha256"] == sha(proof)
    assert payload["result"]["artifacts"] == json.loads(proof.read_bytes())["artifacts"]
    assert json.loads((only / "ack.json").read_bytes())["replayed"] == (point == "after-submit")
    if before:
        assert sha(only / "pending.json") == before
        assert inventory(s.bundle) == original and inventory(s.root / "artifacts/okf-sync") == saved
    assert (s.bundle / "change.md").read_text().count("The revised claim is supported.") == 1
    lines = (s.bundle / "log.md").read_text().splitlines()
    assert sum("change.md" in line for line in lines) == 1


@pytest.mark.parametrize(
    "variant", ["no-change", "format", "retire", "reject", "stop", "missing", "validation"]
)
@pytest.mark.parametrize("mode", ["consume generate", "packaged"])
def test_routes(tmp_path, pim_binding, variant, mode):
    s = Session(tmp_path, pim_binding, mode)
    before = inventory(s.bundle)
    page = s.bundle / "change.md"
    stamp = page.read_bytes().split(b"generated:\n")[1].split(b"verified:")[0]
    if variant == "missing":
        (s.ws / "evidence/change.md").unlink()
        out = s.cli("controller-step", codes=(2,))
        assert out["error"]["code"].startswith("okf-")
    elif variant == "validation":
        (s.bundle / "dangling.md").write_text("[missing](../../private.md)")
        before = inventory(s.bundle)
        error = s.compare("validation")
        assert error["result"] == "error"
    elif variant == "no-change":
        state = s.compare(variant)
        s.finish(state)
        _, proof = s.receipt()
        assert proof["disposition"] == "no-change" and not proof["artifacts"]
        assert (
            proof["proposal"]["compared_paths"]
            and proof["proposal"]["evidence"]
            and proof["proposal"]["rationale"]
        )
        assert not list((s.root / "artifacts/okf-sync").glob("*.manifest.json"))
        assert inventory(s.bundle) == before
        return
    else:
        state = s.compare(variant)
        if variant in {"reject", "stop"}:
            iv = s.approve(state, variant)
            assert s.step()["result"] == "blocked-human"
            s.cli("close", "--owner", "change", codes=(2,))
            s.cli(
                "answer",
                "--request",
                iv["request_id"],
                "--generation",
                str(iv["generation"]),
                "--choice",
                "approve",
                "--actor",
                "second-human",
                codes=(2,),
            )
            assert s.step()["result"] == "blocked-human"
        else:
            s.approve(state)
            s.finish()
            _, record = s.receipt()
            assert record["artifacts"]["bundle/change.md"] == sha(page)
            if variant == "format":
                assert stamp in page.read_bytes() and "status: stable" in page.read_text()
                assert record["trust"][0]["trust"] == "human-reviewed"
            else:
                assert (
                    "deprecated" in page.read_text() and "The old concept was withdrawn." in page.read_text()
                )
                assert "The original claim.[^public]" in page.read_text()
                assert record["trust"][0]["trust"] == "unverified"
            return
    assert inventory(s.bundle) == before
    assert not history(s)
    assert not list(s.root.rglob("*.receipt.json"))


@pytest.mark.parametrize(
    "point,damage",
    [
        ("before-submit", "file"),
        ("before-submit", "remove"),
        ("before-submit", "alter"),
        ("after-submit", "file"),
        ("after-submit", "remove"),
    ],
)
def test_submit_boundary(tmp_path, pim_binding, point, damage):
    s = Session(tmp_path, pim_binding)
    reviewed(s)
    attempt = s.crash(point)
    assert attempt is not None
    pending = attempt / "pending.json"
    receipt, proof = s.receipt()
    target = s.bundle / "change.md"
    path = target if damage == "file" else receipt
    saved = path.read_bytes()
    reply = sha(pending)
    expected = proof["artifacts"]
    assert json.loads(pending.read_bytes())["result"]["artifacts"] == expected
    edit = b"A later human edit.\n"
    if damage == "remove":
        path.unlink()
    else:
        path.write_bytes(edit)

    def unchanged():
        assert sha(pending) == reply and json.loads(pending.read_bytes())["result"]["artifacts"] == expected
        assert not path.exists() if damage == "remove" else path.read_bytes() == edit

    s.cli("resume")
    if point == "before-submit":
        failure = s.cli("controller-step", codes=(2,))
        assert failure["result"] == "error"
        assert not (attempt / "ack.json").exists()
        unchanged()
        if damage == "file":
            (tmp_path / "editor-backup").write_bytes(path.read_bytes())
        path.write_bytes(saved)
        assert sha(receipt) == json.loads(pending.read_bytes())["outputs"]["receipt_sha256"]
    s.finish()
    assert json.loads((attempt / "ack.json").read_bytes())["replayed"] == (point == "after-submit")
    if point == "after-submit":
        unchanged()
    elif damage == "file":
        target.write_bytes((tmp_path / "editor-backup").read_bytes())
    if damage == "file":
        error = s.cli("publish", "--refuse-drift", codes=(2,))
        assert "bundle/change.md" in json.dumps(error)
    assert sha(pending) == reply


@pytest.mark.parametrize("damage", ["workspace", "bundle"])
@pytest.mark.parametrize("partial", [False, True])
def test_same_bytes_other_destination(tmp_path, pim_binding, partial, damage):
    s = Session(tmp_path, pim_binding)
    doc = reviewed(s)
    if partial:
        s.crash("first")
        s.cli("resume")
    original = s.ws if damage == "workspace" else s.bundle
    detached = original.rename(tmp_path / "detached")
    shutil.copytree(detached, original)
    saved = inventory(detached)
    assert inventory(original) == saved
    s.cli("controller-step", codes=(2,))
    assert inventory(original) == inventory(detached) == saved
    assert not list(s.root.rglob("*.receipt.json"))
    original.rename(tmp_path / "unapproved")
    detached.rename(original)
    s.finish()
    check_update(s, doc)
    assert inventory(tmp_path / "unapproved") == saved


def test_exclusive_writer_and_reconciliation(tmp_path, pim_binding):
    first = Session(tmp_path / "one", pim_binding)
    second = Session(tmp_path / "two", pim_binding, ws=first.ws)
    a = reviewed(first)
    b = reviewed(second)
    assert a["destination_binding_sha256"] != b["destination_binding_sha256"]
    backup = inventory(first.bundle)
    attempt = first.crash("first")
    assert attempt is not None
    log = first.bundle / "log.md"
    log.write_text("Human observation.\n")
    interrupted = inventory(first.bundle)
    second.cli("controller-step", codes=(2,))
    assert inventory(first.bundle) == interrupted
    first.cli("resume")
    pause = first.step()
    request = pause["interventions"][0]
    assert request["hook"] == "okf-reconcile"
    report = json.loads((first.root / request["report_path"]).read_bytes())
    assert report["observed"]["log.md"] == sha(log)
    assert any(r["path"] == "change.md" and r["action"] == "restore" for r in report["restore"])
    assert first.cli("observe", codes=(0, 10, 11, 12))["interventions"][0]["subject"] == request["subject"]
    for s in (first, second):
        assert not list(s.root.rglob("*.receipt.json"))
    assert inventory(first.bundle) == interrupted
    first.approve(pause, "reconcile")
    first.step()
    assert inventory(first.bundle) == dict(backup, **{"log.md": interrupted["log.md"]})
    assert not list(first.root.rglob("*.receipt.json"))
    assert json.loads((attempt / "pending.json").read_bytes())["kind"] == "fail"
    assert (attempt / "ack.json").exists()
    second.cli("controller-step", codes=(2,))
    fresh = Session(tmp_path / "fresh", pim_binding, ws=first.ws)
    doc = reviewed(fresh)
    fresh.finish()
    check_update(fresh, doc)
    assert log.read_text().count("Human observation.") == 1
    assert not list(first.bundle.rglob(".okf-*"))


def configure(ws, choice):
    selection = next((ws / "evidence").glob("*.json"))
    edn = (EXAMPLE / "plan.edn").read_text()
    old = sha(selection)
    selection.write_text(json.dumps(choice, indent=2) + "\n")
    assert edn.count(old) == 1
    return edn.replace(old, sha(selection))


def feedback_checkout(ws, pim, missing):
    from momotron_lib import pim_backend, render, serve

    from tests.test_graph_tools import PLAN

    root = ws / "plans/demo"
    root.mkdir(parents=True)
    (root / "plan.edn").write_text(PLAN)
    rev = pim_backend.doc("validate", root / "plan.edn")["semantic_sha256"]
    (root / "plan.html").write_text(
        f'<meta name="momotron-revision" content="{rev}">' + render.review_scripts({"nodes": {}})
    )
    server = serve.ReviewServer(root)
    try:
        assert (
            server.save_comment(0, dict(id="first", target="plan", author="Alice", text="Original"))[0] == 200
        )
    finally:
        server.server_close()
    snap = root / serve.import_feedback(root)["snapshot"]
    docs = [snap, snap.with_suffix(".md"), root / "plan.html", root / "plan.edn"]
    if missing == "revision":
        docs[2].write_text(docs[2].read_text().replace(rev, "a" * 64))
    if missing == "markdown":
        with docs[1].open("ab") as f:
            f.write(b"New annotation\n")
    choice = json.loads(next((ws / "evidence").glob("*.json")).read_bytes())
    source = choice["sources"][0]
    source.update(
        kind="feedback", files=[dict(path=f.relative_to(ws).as_posix(), sha256=sha(f)) for f in docs]
    )
    if missing == "snapshot":
        snap.unlink()
    if missing == "html":
        docs[2].unlink()
    return configure(ws, choice)


@pytest.mark.parametrize("fault", ["snapshot", "html", "markdown", "revision", None])
def test_feedback_set(tmp_path, pim_binding, fault):
    ws = shutil.copytree(EXAMPLE / "workspace", tmp_path / "copy")
    edn = feedback_checkout(ws, pim_binding, fault)
    run = Session(tmp_path, pim_binding, ws=ws, plan=edn)
    before = inventory(ws)
    if fault:
        from momotron_lib import okf_protocol
        from momotron_lib.okf_boundary import snapshot

        # Each rejection must come from evidence verification. The unmodified official
        # validator sees the bundle only, so it accepts the same workspace.
        with pytest.MonkeyPatch.context() as env:
            for key in ("HOME", "UV_CACHE_DIR", "UV_OFFLINE", "UV_PYTHON_DOWNLOADS"):
                env.setenv(key, run.env[key])
            with snapshot(ws, "bundle") as tree:
                assert (
                    okf_protocol.run("validate", tree, "2026-12-26T00:00:00Z").evidence["verdict"] == "pass"
                )
        run.cli("controller-step", codes=(2,))
        assert inventory(ws) == before and not history(run)
        assert not list(run.root.rglob("*.receipt.json"))
    else:
        doc = reviewed(run)
        run.finish()
        check_update(run, doc)


def providers(s):
    settings = json.loads((s.root / "inputs/manifest.json").read_bytes())["bundled_tools"]["okf"]
    return {name: entry["source"] for name, entry in settings["capabilities"].items()}


@pytest.mark.parametrize(
    "mode", ["consume generate", "none", "consume", "generate", "wrong consume generate"]
)
def test_portable_install(tmp_path, pim_binding, mode):
    s = Session(tmp_path, pim_binding, mode)
    expected = {
        cap: ("user" if cap in mode and "wrong" not in mode else "packaged")
        for cap in ("consume", "generate")
    }
    assert providers(s) == expected
    assert s.cli("resume")["run_id"] == s.run.run_id
    if "consume" in mode:
        shutil.rmtree(s.home / ".agents/skills")
    if mode == "consume generate":
        pin = s.root / "inputs/okf/adapter/okf_adapter.py.lock"
        lock = pin.read_bytes()
        pin.write_bytes(b"untrusted")
        s.cli("controller-step", codes=(2,))
        assert not history(s)
        pin.write_bytes(lock)
    if mode == "none":
        with pytest.MonkeyPatch.context() as patch:
            patch.setitem(s.env, "UV_CACHE_DIR", str(tmp_path / "cold"))
            out = s.cli("controller-step", codes=(2,))
            assert out["result"] == "error" and not history(s)
        s.cli("resume")
    doc = reviewed(s)
    s.finish()
    receipt = check_update(s, doc)
    assert providers(s) == expected
    assert (
        sha(receipt) == json.loads((history(s)[0] / "pending.json").read_bytes())["outputs"]["receipt_sha256"]
    )
    assert doc["validation"]["verdict"] == "pass"
    assert all(p["path"] in {"change.md", "index.md", "log.md"} for p in doc["changes"])


@pytest.mark.parametrize("mode", ["consume generate", "packaged"])
def test_fresh_invocation_needs_new_approval(tmp_path, pim_binding, mode):
    old = Session(tmp_path / "first", pim_binding, mode)
    state = old.compare()
    iv = old.approve(state)
    old.finish()
    prior = inventory(old.root / "artifacts/okf-sync")
    ws = old.ws
    witness = ws / "evidence/change.md"
    witness.write_text("The replacement definition takes effect next month.\n")
    selected = json.loads(next((ws / "evidence").glob("*.json")).read_bytes())
    selected["sources"][0]["files"][0]["sha256"] = sha(witness)
    selected["accepted_statement"] = witness.read_text().strip()
    selected["change_id"] = "change-v2"
    next_run = Session(tmp_path / "next", pim_binding, mode, ws, plan=configure(ws, selected))
    before = inventory(next_run.bundle)
    pause = next_run.compare("later")
    gate = pause["interventions"][0]
    assert gate["subject"] != iv["subject"] and gate["request_id"] != iv["request_id"]
    next_run.cli(
        "answer",
        "--request",
        iv["request_id"],
        "--generation",
        str(iv["generation"]),
        "--choice",
        "approve",
        "--actor",
        "operator-2",
        codes=(2,),
    )
    assert inventory(next_run.bundle) == before and not history(next_run)
    assert next_run.step()["interventions"][0]["request_id"] == gate["request_id"]
    next_run.approve(pause)
    next_run.finish()
    assert selected["accepted_statement"] in (next_run.bundle / "change.md").read_text()
    assert next_run.receipt()[1]["approval"]["request_id"] == gate["request_id"]
    assert inventory(old.root / "artifacts/okf-sync") == prior
    assert old.receipt()[1]["approval"]["request_id"] == iv["request_id"]


def test_simultaneous_writers(tmp_path, pim_binding):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    a = Session(tmp_path / "a", pim_binding)
    b = Session(tmp_path / "b", pim_binding, ws=a.ws)
    manifests = [reviewed(s) for s in (a, b)]
    start = Barrier(2)

    def advance(s):
        start.wait(timeout=15)
        return s.cli("controller-step", codes=(2, 10))

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(advance, [a, b]))
    assert sorted(r["result"] for r in outcomes) == ["error", "work-ready"]
    idx = next(i for i, r in enumerate(outcomes) if r["result"] == "work-ready")
    winner = (a, b)[idx]
    loser = (b, a)[idx]
    winner.finish(outcomes[idx])
    check_update(winner, manifests[idx])
    assert not list(loser.root.rglob("*.receipt.json"))
    assert (a.bundle / "change.md").read_text().count("The revised claim is supported.") == 1
    assert not list(a.bundle.rglob(".okf-*"))


@pytest.mark.parametrize("fault", ["stop", "edit-after-answer"])
def test_recovery_answer_has_no_general_write_authority(tmp_path, pim_binding, fault):
    s = Session(tmp_path, pim_binding)
    reviewed(s)
    attempt = s.crash("first")
    assert attempt is not None
    s.cli("resume")
    log = s.bundle / "log.md"
    log.write_text("An operator addition.\n")
    pause = s.step()
    request = s.approve(pause, "stop" if fault == "stop" else "reconcile")
    if fault == "edit-after-answer":
        log.write_text("A newer edit after the decision.\n")
    snap = inventory(s.bundle)
    if fault == "stop":
        assert s.step()["result"] == "blocked-human"
        assert s.step()["result"] == "blocked-human"
    else:
        s.cli("controller-step", codes=(2, 10, 11, 12))
    assert inventory(s.bundle) == snap
    assert not list(s.root.rglob("*.receipt.json")) and not (attempt / "pending.json").exists()
    s.cli(
        "answer",
        "--request",
        request["request_id"],
        "--generation",
        str(request["generation"]),
        "--choice",
        "reconcile",
        "--actor",
        "new-reviewer",
        codes=(2,),
    )
    assert inventory(s.bundle) == snap


@pytest.mark.parametrize("choice", ["approve", "reject"])
def test_native_foreground(tmp_path, pim_binding, choice):
    s = Session(tmp_path, pim_binding)
    original = inventory(s.bundle)

    def launch():
        out = s.cli("execute", "--wait", "--workspace", s.ws, codes=(0, 11, 12))
        assert out["receipt"]["mode"] == "native"
        assert not json.loads((s.root / "controller.json").read_bytes()).get("lease")
        return out

    first = launch()
    assert first["result"] == "in-progress" and first["foreground"]["action"] == "okf-context", first
    assert launch()["foreground"] == first["foreground"]
    assert inventory(s.bundle) == original
    state = s.compare(launch=launch)
    assert state["result"] == "blocked-human", state
    iv = state["interventions"][0]
    assert iv["request_id"] and iv["generation"] and iv["options"] and state["reason"], iv
    assert launch()["interventions"][0]["request_id"] == iv["request_id"]
    s.cli(
        "answer",
        "--request",
        iv["request_id"],
        "--generation",
        str(int(iv["generation"]) + 1),
        "--choice",
        "approve",
        "--actor",
        "operator",
        codes=(2,),
    )
    assert inventory(s.bundle) == original
    s.approve(state, choice)
    assert inventory(s.bundle) == original
    after = launch()
    if choice == "approve":
        assert after["result"] == "completed", after
        assert inventory(s.bundle) != original
    else:
        assert after["result"] == "blocked-human" and inventory(s.bundle) == original, after
    assert not list((s.root / "sessions").glob("*.json"))
