"""Public service qualification. From the checkout root with a fresh local evidence directory:

    MOMOTRON_PIM_REQUIRE=1 MOMOTRON_MATRIX_OUTPUT="$PWD/.pytest_cache/qualification" \
      uv run --frozen --no-sync pytest -q tests/test_supervisor_public.py
    uv run --frozen --no-sync tests/supervisor_evidence.py .pytest_cache/qualification

The collector prints the sanitized report and exits 1 for missing cases. Exclusive
record creation prevents combining repeated runs in the same directory.
"""
import json
import os
import signal
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path

import pytest
from momotron_lib import graph_execute as X, graph_layout as G, graph_planning as P
from momotron_lib import observer_shutdown, observer_control
from supervisor_evidence import CONTRACT, EXPECTED, collect, project_record
from test_graph_execute import ENTRY, _env, one_result_per_attempt


def await_value(read, seconds):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        value = read()
        if value:
            return value
        time.sleep(0.05)
    pytest.fail('public service barrier expired')


def read(path):
    return json.loads(path.read_bytes()) if path.is_file() else {}


class Checkout:
    def __init__(self, root, planner, fake):
        self.root = root
        self.env = _env(root, Path(planner.pim.__file__).resolve().parents[1])
        self.env.update(PATH=str(fake['bin']) + os.pathsep + self.env['PATH'],
                        MOMOTRON_SERVICE_ROOT=str(root / 'registry'), FAKE_ACPX_LOG=str(fake['log']),
                        UV_OFFLINE='1', MOMOTRON_PIM_REQUIRE='1')
        self.servers = []
        self.children = []

    def call(self, *args, **environment):
        result = subprocess.run([sys.executable, str(ENTRY), *map(str, args)], cwd=self.root,
                                env={**self.env, **environment}, capture_output=True, timeout=CONTRACT['caller'])
        assert result.returncode == 0, result.returncode
        return json.loads(result.stdout)

    def register(self, planner, workspace):
        run = planner.run
        return self.call('service', 'register', run.plan.name, '--project', run.plan.project_root,
                         '--workspace', workspace, '--run', run.run_id, '--poll', CONTRACT['poll'],
                         '--timeout', CONTRACT['worker'], '--restart-delays', 1, 2, 3)['id']

    def serve(self):
        child = subprocess.Popen([sys.executable, str(ENTRY), 'service', 'serve'], env=self.env, cwd=self.root,
                                 stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                 start_new_session=True)
        self.servers.append(child)
        return child

    def shutdown(self):
        started = time.monotonic()
        for child in self.servers:
            if child.poll() is None:
                child.terminate()
        for child in self.servers:
            try:
                output = child.communicate(timeout=max(.01, CONTRACT['shutdown'] - (time.monotonic() - started)))[0]
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait(timeout=1)
                raise
            if not output and child.returncode == -signal.SIGTERM:
                continue
            report = json.loads(output)
            assert child.returncode == 0 and not report['unknown'], report
        self.servers.clear()
        return time.monotonic() - started

    def close(self):
        try:
            self.shutdown()
        finally:
            errors = []
            for child in self.servers:
                if child.poll() is None:
                    child.kill()
                child.wait(timeout=CONTRACT['reap'])
            self.servers.clear()
            for rid in self.children:
                try:
                    self.call('service', 'stop', rid, '--hard')
                except (AssertionError, subprocess.TimeoutExpired, ValueError) as exc:
                    errors.append(type(exc).__name__)
            assert not errors, errors


@contextmanager
def waiting_client(client, planner, workspace, marker):
    run = planner.run
    argv = [sys.executable, str(ENTRY), 'graph', 'execute', str(run.plan.given_path), '--project',
            str(run.plan.given_project_root), '--run', run.run_id, '--controller', 'native', '--wait',
            '--workspace', str(workspace), '--timeout', str(CONTRACT['worker'])]
    proc = subprocess.Popen(argv, cwd=client.root, env={**client.env, 'FAKE_WORKER_PAUSE': str(marker)},
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    try:
        yield proc
    finally:
        if proc.poll() is None:
            proc.kill()
        proc.wait(timeout=CONTRACT['reap'])


def execute_detached(client, planner, workspace, point, marker):
    run = planner.run
    reply = client.call('graph', 'execute', run.plan.given_path, '--project', run.plan.given_project_root,
                        '--run', run.run_id, '--controller', 'native', '--workspace', workspace,
                        '--timeout', CONTRACT['worker'], FAKE_WORKER_PAUSE=str(marker),
                        **{X.CRASH_ENV: f'{point}:do:t1'})
    return 0, reply


def proof(planner, workspace, log):
    with G.open_run_store(planner.pim, planner.run) as store:
        view = P.Planner(planner.run, planner.pim, store)
        rows = one_result_per_attempt(X.Controller(view, workspace, None))
    accepted = [row for row in rows if row.get('hook') == 'work' and row['owner'] == 't1']
    directory = planner.run.path / 'attempts' / accepted[0]['attempt']
    assert [row['owner'] for row in accepted] == ['t1']
    assert sorted(row['owner'] for row in rows if row.get('hook') == 'work') == ['t1', 't2', 't3']
    pending = read(directory / 'pending.json')
    ack = read(directory / 'ack.json')['ack']
    assert len(accepted) == 1 and ack['attempt'] == directory.name
    assert accepted[0]['status'] == 'succeeded' and pending['claimant'] == 'worker'
    prompts = sum(directory.name in line for line in log.read_text().splitlines() if 'prompt' in line)
    assert prompts == 1
    return directory, dict(prompts=prompts, acceptances=len(accepted), accepted_digest=planner.pim.result_digest('complete', accepted[0].get('outputs') or {}, accepted[0].get('result')),
                pending_digest=pending['result_sha256'], receipt_digest=ack['result_sha256'])


@pytest.mark.parametrize('backend', EXPECTED['stores'])
@pytest.mark.parametrize('case', EXPECTED['cases'])
def test_service_public(setup, workspace, tmp_path, fake_acpx, case, backend):
    import shutil
    import secrets

    start = time.monotonic()
    canary = secrets.token_hex(16)
    backend_case = EXPECTED['cases'][case]
    assert os.getenv('MOMOTRON_PIM_REQUIRE') == '1', 'real store qualification required'
    adapter = fake_acpx['bin'] / 'acpx'
    lines = adapter.read_text().splitlines(keepends=True)
    lines.insert(1, f"import os\nassert 'PRIVATE_CANARY' not in os.environ\nos.environ['FAKE_ACPX_LOG'] = os.path.join({str(tmp_path)!r}, ('B' if 'B' in os.path.relpath(os.getcwd(), {str(tmp_path)!r}).split(os.sep) else 'A'), 'adapter.log')\n")
    lines.insert(2, '''
import sys, time
def audit(event, data):
    if event == 'open' and os.path.basename(str(data[0])) == 't1.txt' and data[1] == 'w':
        with open(os.environ['FAKE_ACPX_LOG'] + '.effects', 'a') as stream:
            stream.write(str(time.monotonic_ns()) + chr(10))
sys.addaudithook(audit)
''')
    if case in ('dual-owner', 'drain', 'suspend-resume', 'surviving-dispatch'):
        lines.insert(2, f"if os.environ['FAKE_ACPX_LOG'].endswith('/A/adapter.log'): os.environ.update(FAKE_WORKER_PAUSE={str(tmp_path / 'paused')!r}, FAKE_BACKGROUND_DISPATCH={str(tmp_path / 'started')!r})\n")
    fault = EXPECTED['cases'][case].get('fault')
    gate = tmp_path / 'writer-gate'
    check_dead = case in ('copied-turn', 'unreleased-turn')
    attacked = 't1' if case in ('unreleased-turn', 'detached-edit') else 't2'
    if case == 'detached-edit':
        os.mkfifo(gate, mode=0o600)
        lines.insert(2, f"os.environ.update(FAKE_DETACHED_WRITER={str(gate)!r}, FAKE_RELEASE='wrong')\n")
    elif case == 'unreleased-turn':
        lines.insert(2, "os.environ['FAKE_UNCERTAIN_TURN'] = '1'\n")
    elif fault:
        lines.insert(2, f"os.environ['FAKE_TURN_FAULT'] = {fault!r}\n")
    adapter.write_text(''.join(lines))
    projects = {}
    client = None
    marker = tmp_path / 'paused'
    marker.touch()
    try:
        for alias in backend_case['projects']:
            planner = setup(backend=backend, project=tmp_path / alias / 'exec project')
            ws = tmp_path / alias / 'checkout'
            shutil.copytree(workspace, ws)
            if not client:
                client = Checkout(tmp_path, planner, fake_acpx)
                if case == 'dual-owner':
                    client.env['PRIVATE_CANARY'] = canary
            if case == 'waiter-loss':
                with waiting_client(client, planner, ws, marker) as caller:
                    await_value(lambda: read(planner.run.path / 'controller.json').get('dispatch_attempt'), 25)
                    original = read(planner.run.path / 'controller.json')['native']
                    rid = client.register(planner, ws)
                    client.children.append(rid)
                    projects[alias] = planner, ws, rid
                    assert caller.poll() is None
                assert caller.returncode == -signal.SIGKILL
                continue
            if case == 'surviving-dispatch':
                client.call('graph', 'execute', planner.run.plan.given_path, '--project', planner.run.plan.given_project_root,
                            '--run', planner.run.run_id, '--controller', 'native', '--workspace', ws,
                            '--timeout', CONTRACT['worker'])
                await_value(lambda: (tmp_path / 'started.ready').exists(), CONTRACT['worker'])
                original = read(planner.run.path / 'controller.json')['native']
            if case in ('after-result', 'before-submit', 'after-submit'):
                code, launched = execute_detached(client, planner, ws, case, marker)
                assert code == 0, launched
                await_value(lambda: read(planner.run.path / 'controller.json').get('dispatch_attempt'), 20)
                await_value(lambda: (tmp_path / alias / 'adapter.log').exists() or
                            read(planner.run.path / 'controller.json')['native'].get('outcome'), 10)
                initial = read(planner.run.path / 'controller.json')['native']
                assert not initial.get('outcome'), initial.get('reason')
            rid = client.register(planner, ws)
            client.children.append(rid)
            projects[alias] = planner, ws, rid
        if len(projects) == 2:
            assert projects['A'][0].run.run_id == projects['B'][0].run.run_id
        client.env['PRIVATE_CANARY'] = canary
        outage = time.monotonic()
        if case == 'surviving-dispatch':
            from momotron_lib import worker_deadline as writer
            assert original['boot'] == writer.boot() and original['tick'] == writer.process_identity(original['pid'])
            os.kill(original['pid'], signal.SIGKILL)
            await_value(lambda: writer.process_state(original['pid'], original['tick']) == 'dead', 3)
            client.call('service', 'serve', '--once')
            assert len(list((planner.run.path / 'controller').glob('native-*/receipt.json'))) == 1
            assert not (tmp_path / 'A/adapter.log.effects').exists()
        client.serve()
        if case == 'detached-edit':
            planner, ws, rid = projects['A']
            await_value(lambda: (tmp_path / 'writer-gate.ready').exists(), CONTRACT['worker'])
            current = read(planner.run.path / 'controller.json')['dispatch_attempt']
            directory = planner.run.path / 'attempts' / current
            await_value(lambda: read(directory / 'worker-deadline.json').get('exit') == 0, 10)
            assert (ws / 't1.txt').read_text() == 'initial'
            assert not (directory / 'ack.json').exists()
            with os.fdopen(os.open(gate, os.O_WRONLY | os.O_NONBLOCK), 'wb') as pipe:
                pipe.write(b'1')
            await_value(lambda: (tmp_path / 'writer-gate.finished').exists(), 5)
            assert (ws / 't1.txt').read_text() == 'initial final'
        if case in ('drain', 'suspend-resume'):
            planner, ws, rid = projects['A']
            await_value(lambda: (tmp_path / 'started.ready').exists(), CONTRACT['worker'])
            current = read(planner.run.path / 'controller.json')['dispatch_attempt']
            folder = planner.run.path / 'attempts' / current
            command = 'drain' if case == 'drain' else 'suspend'
            client.call('service', command, rid)
            marker.unlink()
            await_value(lambda: (folder / 'result.json').exists(), CONTRACT['worker'])
            if case == 'drain':
                await_value(lambda: (folder / 'ack.json').is_file(), CONTRACT['worker'])
            else:
                assert not (folder / 'pending.json').exists() and not (folder / 'ack.json').exists()
            assert read(planner.run.path / 'controller.json')['dispatch_attempt'] == current
            client.call('service', 'resume', rid)
        elif len(projects) == 1:
            marker.unlink()
        if len(projects) == 2:
            client.serve()
        output = {}
        for alias in reversed(projects):
            planner, ws, rid = projects[alias]
            run = planner.run
            def observe_hold():
                view = client.call('graph', 'observe', run.plan.given_path, '--project', run.plan.given_project_root,
                                   '--run', run.run_id)
                return view.get('recovery') or {}

            def completed():
                for receipt in (run.path / 'controller').glob('native-*/receipt.json'):
                    doc = read(receipt)
                    if check_dead and doc.get('ready'):
                        from momotron_lib import worker_deadline as writer
                        if writer.process_state(doc['pid'], doc['tick']) == 'dead':
                            return doc
                    if doc.get('outcome', {}).get('result') and (fault or doc['outcome']['result'] == 'completed'):
                        return doc
                return None
            try:
                final = await_value(completed, CONTRACT['other_progress'])
            except pytest.fail.Exception:
                diagnostic = client.call('service', 'inspect', rid)
                state = read(run.path / 'supervision.json')
                native = read(run.path / 'controller.json').get('native') or {}
                print('barrier', {k: diagnostic.get(k) for k in ('observed', 'reason', 'next_action')},
                      state.get('wait', {}).get('reason'), (state.get('reservation') or {}).get('phase'),
                      native.get('phase'), native.get('reason'))
                raise
            progress = time.monotonic() - outage
            if case == 'waiter-loss':
                assert (final['launch_id'], final['pid']) == (original['launch_id'], original['pid'])
            inspected_at = time.monotonic()
            status = client.call('service', 'inspect', rid)
            latency = time.monotonic() - inspected_at
            assert status['id'] == rid and final['ready']
            if fault:
                if check_dead:
                    decision = observe_hold()
                    assert decision.get('decision') == 'hold' and decision.get('next_action'), sorted(decision.keys())
                    assert decision['reason'] == 'missing-completion'
                else:
                    assert final['outcome']['reason'] == 'controller-busy'
                directory, = [file.parent for file in (run.path / 'attempts').glob('*/packet.json')
                              if read(file).get('owner') == attacked and not read(file).get('hook')]
                assert (directory / 'result.json').is_file()
                for leaf in ('ack.json', 'pending.json', 'worker-completion.json'):
                    assert not (directory / leaf).exists()
                with G.open_run_store(planner.pim, run) as store:
                    view = P.Planner(run, planner.pim, store)
                    rows = X.Controller(view, ws, None).attempts()
                    target, = [row for row in rows if row['attempt'] == directory.name]
                    assert target['status'] == 'running'
                prompts = sum(directory.name in line for line in (tmp_path / alias / 'adapter.log').read_text().splitlines()
                              if 'prompt' in line)
                assert prompts == 1
                first = (directory / 'result.json').read_bytes()
                for _ in range(2):
                    client.call('service', 'serve', '--once')
                    if check_dead:
                        assert observe_hold() == decision
                        assert decision['attempt'] == directory.name
                    assert (directory / 'result.json').read_bytes() == first
                    assert not (directory / 'ack.json').exists()
                assert not any((directory / leaf).exists() for leaf in ('ack.json', 'pending.json'))
                receipts = list((run.path / 'controller').glob('native-*/receipt.json'))
                owners = observer_shutdown.inspect(run, observer_control.control(run)['generation'] + 1)
                result = decision['reason'] if check_dead else final['outcome']['result']
                output[alias] = dict(reason=result, prompts=prompts, controllers=len(receipts),
                                     inspect=latency, other_progress=progress, acceptances=int(target['status'] == 'succeeded'),
                                     acknowledgments=int((directory / 'ack.json').exists()),
                                     guarded_closes=int(attacked in final.get('outcome', {}).get('closed', [])),
                                     unaccounted_children=len(owners['unknown']) + len(owners['live']),
                                     duplicate_writers=max(0, prompts - 1),
                                     unsafe_acceptances=int(target['status'] != 'running'),
                                     missing_decisions=int(not (decision if check_dead else final['outcome'].get('reason'))),
                                     ordered=(directory / 'packet.json').stat().st_mtime_ns <=
                                     (directory / 'result.json').stat().st_mtime_ns)
                continue
            directory, record = proof(planner, ws, tmp_path / alias / 'adapter.log')
            assert len(final['outcome']['closed']) == 6
            reply = client.call('graph', 'worker-reply', run.plan.given_path, '--project', run.plan.given_project_root,
                                '--run', run.run_id, '--attempt', directory.name)
            assert reply['replayed']
            assert proof(planner, ws, tmp_path / alias / 'adapter.log') == (directory, record)
            if alias == 'B':
                assert marker.exists()
                assert not (tmp_path / 'A' / 'adapter.log.effects').exists()
                marker.unlink()
                outage = time.monotonic()
            ack = read(directory / 'ack.json')
            receipts = list((run.path / 'controller').glob('native-*/receipt.json'))
            starts = [read(p) for p in receipts]
            assert all(row['run_id'] == run.run_id for row in starts)
            assert len({row['launch_id'] for row in starts}) == len(starts)
            pin = read(directory / 'worker-deadline.json')
            assert pin['seconds'] == CONTRACT['worker']
            assert pin['native_launch'] in {row['launch_id'] for row in starts}
            assert all(row['worker_timeout'] == pin['seconds'] for row in starts)
            assert not any(canary in path.read_text() for path in receipts)
            inventory = observer_shutdown.inspect(run, observer_control.control(run)['generation'] + 1)
            effects = (tmp_path / alias / 'adapter.log.effects').read_text().splitlines()
            pending = read(directory / 'pending.json')
            assert X.T.sha256_file(ws / 't1.txt') == pending['result']['artifacts']['t1.txt']
            sequence = ['packet.json', 'worker-completion.json', 'pending.json', 'ack.json']
            stamps = [(directory / name).stat().st_mtime_ns for name in sequence]
            record.update(controllers=len(starts), effects=len(effects), guarded_closes=final['outcome']['closed'].count('t1'),
                          reason=final['outcome']['result'], ordered=stamps == sorted(stamps), replayed=reply['replayed'],
                          inspect=latency, other_progress=progress, duplicate_writers=max(0, record['prompts'] - 1),
                          missing_decisions=int(not ack.get('ack')), unsafe_acceptances=int(not pin.get('released')),
                          unaccounted_children=len(inventory['unknown']) + len(inventory['live']))
            output[alias] = record
        shutdown = client.shutdown()
        for alias, (planner, ws, rid) in projects.items():
            client.call('service', 'stop', rid, '--hard')
            client.children.remove(rid)
        name = backend + '-' + case
        for alias, record in output.items():
            record.update(shutdown=shutdown, outer=time.monotonic() - start)
            output[alias] = project_record(record, case)
        body = dict(version=EXPECTED['version'], alias=name, projects=output)
        serialized = json.dumps(body, sort_keys=True)
        assert canary not in serialized and str(tmp_path) not in serialized
        directory = Path(os.environ.get('MOMOTRON_MATRIX_OUTPUT', tmp_path / 'records'))
        if 'MOMOTRON_MATRIX_OUTPUT' in os.environ:
            assert directory.resolve().is_relative_to(Path(__file__).resolve().parents[1])
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        target = directory / (name + '.json')
        with target.open('x') as stream:
            stream.write(serialized)
        print(serialized)
    finally:
        marker.unlink(missing_ok=True)
        if client:
            client.close()

def test_evidence_boundary(tmp_path):
    secret = 'PRIVATE-SESSION-CANARY'
    for backend in EXPECTED['stores']:
        for case, entry in EXPECTED['cases'].items():
            alias = backend + '-' + case
            sample = dict(prompts=1, controllers=entry['launches'], unaccounted_children=0,
                          duplicate_writers=0, unsafe_acceptances=0, missing_decisions=0,
                          inspect=0.2, shutdown=0.5, outer=10, other_progress=4,
                          ordered=True, reason=entry['reason'], private_session=secret)
            if 'fault' in entry:
                sample.update(acceptances=0, guarded_closes=0, acknowledgments=0)
            else:
                sample.update(acceptances=1, guarded_closes=1, effects=1, replayed=True,
                              accepted_digest='a' * 64, pending_digest='a' * 64, receipt_digest='a' * 64)
            record = dict(alias=alias, version=1, projects={key: sample for key in entry['projects']},
                          private_workspace=str(tmp_path), authorization=secret)
            (tmp_path / (alias + '.json')).write_text(json.dumps(record))
    public = json.dumps(collect(tmp_path))
    assert secret not in public and str(tmp_path) not in public
    path = tmp_path / 'edn-dual-owner.json'
    data = read(path)
    path.unlink()
    with pytest.raises(FileNotFoundError):
        collect(tmp_path)
    for key, bad in [('inspect', CONTRACT['inspect'] + .01), ('shutdown', float('nan')),
                     ('duplicate_writers', 1), ('accepted_digest', 'b' * 64), ('ordered', False)]:
        changed = {**data, 'projects': {**data['projects'], 'A': {**data['projects']['A'], key: bad}}}
        path.write_text(json.dumps(changed))
        with pytest.raises(ValueError):
            collect(tmp_path)
