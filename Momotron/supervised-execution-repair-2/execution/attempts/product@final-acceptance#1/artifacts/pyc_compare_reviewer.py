"""Reviewer probe: compare a cached .pyc (predecessor-reviewed source) with current source.

Run with the interpreter that wrote the pyc:
  uv run --no-python-downloads --python 3.14 python -I <this> <pyc> <source.py>
Reports the source mtime/size recorded in the pyc header and whether code objects are equal
ignoring line numbers, positions and filenames (equal => formatting/comment-only change).
"""

import importlib.util
import marshal
import struct
import sys
import time
import types

pyc, src = sys.argv[1], sys.argv[2]
data = open(pyc, "rb").read()
assert data[:4] == importlib.util.MAGIC_NUMBER, "pyc magic does not match this interpreter"
flags, mtime, size = struct.unpack("<III", data[4:16])
old = marshal.loads(data[16:])
text = open(src, "rb").read()
new = compile(text, src, "exec")
print(f"pyc header: source mtime {time.strftime('%Y-%m-%dT%H:%M:%S', time.localtime(mtime))} size {size}")
print(f"current source size {len(text)}")

SKIP = {
    "co_firstlineno",
    "co_linetable",
    "co_lnotab",
    "co_filename",
    "co_positions",
    "co_lines",
    "co_exceptiontable",
}


def norm(c):
    out = {}
    for k in dir(c):
        if not k.startswith("co_") or k in SKIP:
            continue
        v = getattr(c, k)
        if callable(v):
            continue
        if k == "co_consts":
            v = tuple(norm(x) if isinstance(x, types.CodeType) else x for x in v)
        out[k] = v
    return out


diffs = []


def walk(a, b, path):
    na, nb = norm(a), norm(b)
    if na == nb:
        return
    ca = {x.co_name: x for x in a.co_consts if isinstance(x, types.CodeType)}
    cb = {x.co_name: x for x in b.co_consts if isinstance(x, types.CodeType)}
    for name in sorted(set(ca) | set(cb)):
        if name not in ca or name not in cb:
            diffs.append(f"{path}.{name}: {'added' if name in cb else 'removed'}")
        else:
            walk(ca[name], cb[name], f"{path}.{name}")
    flat = {k for k in na if k != "co_consts" and na[k] != nb.get(k)}
    consts_a = [x for x in a.co_consts if not isinstance(x, types.CodeType)]
    consts_b = [x for x in b.co_consts if not isinstance(x, types.CodeType)]
    if flat or consts_a != consts_b:
        diffs.append(f"{path}: differs in {sorted(flat) + (['co_consts'] if consts_a != consts_b else [])}")


walk(old, new, "<module>")
print("code objects equal ignoring line/position data" if not diffs else "BEHAVIOURAL DIFFERENCES:")
for d in diffs:
    print("  " + d)
