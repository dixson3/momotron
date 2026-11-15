---
type: Evidence
okf_spec: MOMOTRON-DOC
description: Target binding receipt recorded before the first implementation write (REQ-MOMO-001).
---
# Target binding receipt

Recorded 2026-11-14T21:25:23Z, before any other file was written to this checkout.

| Fact | Observed value | Command |
| :-- | :-- | :-- |
| Bound checkout | `/Users/james/workspace/dixson3/momotron` (via `MOMOTRON_TARGET`) | `echo $MOMOTRON_TARGET` |
| Origin | `https://github.com/dixson3/momotron.git` | `git remote get-url origin` |
| Visibility | private (`isPrivate: true`, `visibility: PRIVATE`) | `gh repo view dixson3/momotron --json visibility,isPrivate` |
| Branch | `main`, **unborn** (no commits; `git rev-parse HEAD` fails) | `git rev-parse HEAD` |
| Working tree | clean (0 porcelain entries) | `git status --porcelain` |
| Capability probe | `target binding and clean baseline verified` (exit 0) | plan Capability Gate: Target binding |

The bootstrap plan is `plan-074-james-dixson-b204eb`, authored and tracked in the separate
yoshiko-flow source repository (source revision at binding: `9388d5a`). Product execution in
this repository never depends on that source path; the plan's contract is restated in
[`SPEC.md`](../../SPEC.md) and [`docs/architecture.md`](../architecture.md).

Execution runs in this bound primary checkout. No target worktree was created, because a
worktree requires a foundation commit and target commits require separate execution-time
authorization.
