# Independent reviewer probe for F2/F3 (acceptance of supervised-execution-repair-1).
# Only disposable `sleep` processes started here are ever candidates for a signal.
# Run from repo root: PYTHONPATH=skills/momotron/scripts uv run python <this file>
import platform
import subprocess
import time

from momotron_lib import adapters_ext as X


class _Ledger:
    def transact(self, fn, *a, **k):
        return None, None


class _Bundle:
    def ledger(self):
        return _Ledger()


ad = X.AcpxAdapter({"agent": "pi", "permission": "approve-reads", "timeout": 60}, exe="acpx-not-installed")


def att_for(pid, fp, host=None):
    return {
        "id": "product:n#1",
        "state": "running",
        "receipt": {
            "adapter": "acpx",
            "pid": pid,
            "process": fp,
            "session": "momo-x",
            "cwd": "/nonexistent",
            "identity": {"host": host or platform.node()},
        },
    }


def case(label, proc, att):
    st = ad.status.__func__  # status needs a bundle path; use verify directly instead
    del st
    ok, why = X.verify_owned_process(att["receipt"])
    out = ad.cancel(_Bundle(), att, "reviewer")
    time.sleep(0.3)
    rc = proc.poll()
    print(
        f"{label}: verify=({ok}, {why!r}) signalled={out['signalled']} "
        f"process={'terminated rc=%s' % rc if rc is not None else 'alive'}"
    )
    if rc is None:
        proc.kill()
        proc.wait(timeout=10)


# 1. legitimately owned local group leader: must be signalled
p = subprocess.Popen(["sleep", "30"], start_new_session=True)
case("owned local leader", p, att_for(p.pid, X.process_fingerprint(p.pid)))

# 2. not a group leader (same group as this reviewer): fingerprint matches but must not be signalled
p = subprocess.Popen(["sleep", "30"])
case("non-leader, matching fingerprint", p, att_for(p.pid, X.process_fingerprint(p.pid)))

# 3. pid reused: fingerprint recorded from an earlier process, pid now names a new one
p0 = subprocess.Popen(["sleep", "30"], start_new_session=True)
fp0 = X.process_fingerprint(p0.pid)
p0.kill()
p0.wait()
time.sleep(1.1)  # guarantee a different lstart second
p = subprocess.Popen(["sleep", "30"], start_new_session=True)
case("reused pid (stale fingerprint, pgid set to new pid)", p, att_for(p.pid, dict(fp0, pgid=p.pid)))

# 4. foreign host with a correct fingerprint
p = subprocess.Popen(["sleep", "30"], start_new_session=True)
case("foreign host", p, att_for(p.pid, X.process_fingerprint(p.pid), host="elsewhere.invalid"))

# 5. exited process: status liveness False, cancel does not signal
p = subprocess.Popen(["sleep", "30"], start_new_session=True)
fp = X.process_fingerprint(p.pid)
p.kill()
p.wait()
print("exited:", X.verify_owned_process(att_for(p.pid, fp)["receipt"]))
