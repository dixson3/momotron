---
type: Handoff
okf_spec: MOMOTRON-DOC
description: Bootstrap handoff for momotron 0.1.0 — revisions, evidence, supported behaviour, limits and pending authorizations.
---
# Bootstrap handoff

momotron 0.1.0 was populated by the yoshiko-flow plan `plan-074-james-dixson-b204eb`
(tracker: dixson3/yoshiko-flow issue 472). That plan's beads, tracker and review machinery
stay in yoshiko-flow; nothing here depends on them.

## Configurable planning update (2026-11-14)

The plan [`docs/plans/configurable-planning/`](plans/configurable-planning/plan.md) added
first-class planning execution (REQ-MOMO-014). Repository state after it: `main` now has
**bookkeeping-only** commits for that plan directory (the first is `2368d09`); every
application source, test and document change remains **uncommitted**, as authorized. The
bootstrap working-tree digest below therefore describes the pre-planning tree only and no
longer matches; the plan's `log.md` records the final digest of the changed tree using the
same command. Evidence: [docs/validation/configurable-planning.md](validation/configurable-planning.md).

## Repository revisions

| Repository | Revision | State |
| :-- | :-- | :-- |
| Target `dixson3/momotron` (private, origin verified) | **no commit** — `main` is unborn | All bootstrap files are uncommitted in the bound checkout. Working-tree digest (below) identifies the certified content. |
| Source `dixson3/yoshiko-flow` | `9388d5a` at execution start; the source plan's execution handoff records the final bookkeeping commit | Local commits only; not pushed. |

Target commits were not created because the plan requires explicit execution-time
authorization for them, and the launch withheld it. The certified content is pinned by:

```bash
# sha256 over "<path>\0<sha256>\n" for every non-ignored file except this handoff and the
# operator's harness config .pi/settings.json (not product content; see below)
git ls-files --others --cached --exclude-standard | grep -v -e '^docs/handoff.md$' -e '^\.pi/settings\.json$' | sort \
  | while IFS= read -r f; do printf '%s\0%s\n' "$f" "$(shasum -a 256 "$f" | cut -d' ' -f1)"; done \
  | shasum -a 256
```

Working-tree digest at handoff: `529e928e15e5a84f04b7eb3fe17e8bcfa705e5b876ff38eec315601e9594b97d` over `83` files.

**Certification scope.** The certification covers the **product tree**: every non-ignored file in
this checkout **except** `docs/handoff.md` (this file, which records the digest) and the local
harness configuration `.pi/settings.json`. That configuration is machine-local, not product
content, and is intentionally left in place unmodified; because it is not gitignored, a plain
`git ls-files --others --cached --exclude-standard` listing includes it (85 entries, 84 after
excluding this file) and yields a different digest. Run the command above exactly as written,
from the checkout root, to reproduce the certified digest over 83 files.

## Validation evidence

See [docs/validation/bootstrap.md](validation/bootstrap.md): 210 tests pass on Python 3.13
and 3.12, ruff is clean, the real `npx skills add` install and uv/uvx parity are certified, and
an end-to-end run covers review rejection and revision, research, fresh-session resume, an
interrupted background run and offline relocation. Live acpx and live harness runs are
explicitly **unverified**.

## Supported operations

Since the configurable-planning update: `plan start|status|answer|authorize|extend|revise|
cancel|adopt`; planning as a runner phase with frozen workflows; built-in planning components
(`planning`, `planning-scope`, `planning-investigate`, `planning-draft`,
`planning-review-handoff`, `planning-revision`, `planning-with-research`); designated review
approval gates; override and wrapper examples under `skills/momotron/examples/`.

`init`, `config`, `new`, `freeze`, `validate`, `status`, `render`, `serve`, `feedback import`,
`review start`, `approve`, `ready`, `next`, `claim`, `submit`, `decide`, `gate`, `resume`,
`recover`, `run` (adapters `current`, `command`, `acpx`), `adapter status|cancel` and
`successor`. Built-in processes: `planning-review` and `research`; both are replaceable from
project or user configuration.

## Installation

```bash
npx skills add dixson3/momotron --skill momotron          # once the private repo is pushed
npx skills add /path/to/momotron --skill momotron -y      # from a local checkout (certified)
uvx --from /path/to/momotron momotron version             # checkout (certified)
uv run <installed-skill>/scripts/momotron.py version      # installed copy (certified)
```

## Limitations

- BPMN-inspired subset only: start, end, task, subprocess, exclusive gateway, human gate;
  one node at a time; no parallel, inclusive or event gateways; no BPMN XML.
- Local filesystems only for ledgers; no automatic multi-clone merge.
- External side effects are not exactly-once; ambiguous dispatches need human `recover`.
- Herdr is a future adapter; acpx defaults to `approve-all` so workers can write results.
- Saving comments requires `momotron serve`; `file://` pages are read-only.
- An intermittent browser-test failure was traced to a test-harness defect (an `eval`-based
  wait under the served page's strict CSP) and fixed; details in the validation record.
- Planning under live `acpx`/`command` adapters is not certified; planning prompt quality is
  not evaluated. Revision is bounded rounds, not graph cycles; no parallel planning, graph
  patching, database or Herdr support.
- `.pi/settings.json` in this checkout is pi harness configuration written outside the
  bootstrap (it hides `yf-*` skills here). It is left untouched, is not product content, and is
  excluded from the digest; decide whether to keep or ignore it before the initial commit.

## Pending authorizations

1. **Initial target commit** of the certified tree (and any target worktree, which needs it),
   now including the uncommitted configurable-planning changes.
2. **Push** of the target to the private origin `dixson3/momotron`.
3. **Push** of the yoshiko-flow source plan commits, and the tracker update on issue 472.
4. **Global skill installation** (`npx skills add … -g`) on any machine.
5. **Live certification** of the acpx and command adapters against real agents (paid calls).
6. PyPI publication remains out of scope.
