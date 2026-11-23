# Reviewer probe: AcpxAdapter.cancel signals the receipt pid's process group without the
# host check that probe() applies. A receipt recorded on another machine (relocated bundle)
# or a reused pid therefore SIGTERMs an unrelated local process group.
# Stand-in "unrelated process": a local sleep in its own session whose pid is placed in a
# receipt whose identity.host is foreign. acpx is made unavailable so no session is addressed.
# Run: PYTHONPATH=skills/momotron/scripts uv run python <this file>
import subprocess
import time

from momotron_lib import adapters_ext as X

victim = subprocess.Popen(["sleep", "30"], start_new_session=True)


class _Ledger:
    def transact(self, fn, *a, **k):
        print("  ledger.transact called (interrupt recorded)")
        return None, None


class _Bundle:
    def ledger(self):
        return _Ledger()


ad = X.AcpxAdapter({"agent": "pi", "permission": "approve-reads", "timeout": 60}, exe="acpx-not-installed")
att = {
    "id": "product:n#1",
    "state": "running",
    "receipt": {
        "adapter": "acpx",
        "pid": victim.pid,
        "session": "momo-x",
        "cwd": "/nonexistent",
        "identity": {"host": "another-machine.invalid"},
    },
}
print("probe() on foreign-host receipt:", ad.probe(att))
out = ad.cancel(_Bundle(), att, "alice")
print("cancel() result:", out)
time.sleep(0.5)
rc = victim.poll()
print("unrelated local process after cancel:", f"KILLED rc={rc}" if rc is not None else "alive")
if rc is None:
    victim.kill()
