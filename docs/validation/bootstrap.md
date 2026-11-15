---
type: Evidence
okf_spec: MOMOTRON-DOC
description: Bootstrap certification of momotron 0.1.0 — commands, versions, counts, explicit skips and unverified behaviour.
---
# Bootstrap validation

> Historical record of the 0.1.0 bootstrap. The configurable-planning change is certified
> separately in [configurable-planning.md](configurable-planning.md); under npm 12 the
> installer is invoked as `npx -y --package=skills@1.8.1 skills add …`.

Recorded 2026-11-14 in the bound target checkout (`/Users/james/workspace/dixson3/momotron`)
while executing yoshiko-flow plan `plan-074-james-dixson-b204eb`. Every count below is from a
run whose output was read, not inferred.

## Environment

| Tool | Version |
| :-- | :-- |
| Python (pinned, `.python-version`) | Python 3.13.11 |
| Python (supported floor) | Python 3.12.12 |
| uv | 0.13.7 |
| PyYAML / pytest / ruff / playwright (Python) | 6.0.3 / 9.2.0 / 0.17.5 / 1.65.2 |
| Node.js / Vercel `skills` CLI | v24.20.0 / 1.8.1 (`npx -y skills@1.8.1`) |
| acpx (installed, not exercised live) | 0.22.0 |
| Browser for UI tests | Google Chrome 157.0.8103.39 via Playwright `channel="chrome"` (the bundled Chromium build 1255 was not cached; nothing was downloaded) |
| Host | macOS, `d3-mbp-m5.local` |

## Commands and results

| Command | Result |
| :-- | :-- |
| `uv run pytest -q -rs` (Python 3.13) | **210 passed**, 0 skipped (final run after this document landed) |
| `uv run --python 3.12 --isolated --with pytest --with pyyaml --with playwright==1.65.2 --with ruff pytest -q -rs` | **210 passed**, 0 skipped |
| `uv run ruff check .` | All checks passed (exit 0) |
| `npx -y skills@1.8.1 add <checkout> --list` (isolated HOME, telemetry off) | exit 0, lists `momotron` |
| `npx -y skills@1.8.1 add <checkout> --skill momotron -y --agent claude-code --copy` | exit 0; 51 files at `.claude/skills/momotron/`; no symlinks; no checkout paths |
| installed copy: `uv run .claude/skills/momotron/scripts/momotron.py init/new/freeze/validate/render` | all exit 0; research process frozen from `catalog:research` |
| `uvx --no-cache --from <checkout> momotron` vs `uv run skills/momotron/scripts/momotron.py` | identical JSON for `version`, `validate`, `status`, `config` (skill_root excluded) |

The two final runs include the two handoff-document tests; before these documents existed the
same suites reported 208 passed and those 2 failed, as designed.

## Test counts by module

| Module | Tests | Requirement |
| :-- | :-- | :-- |
| `test_coverage.py` | 4 | REQ-MOMO-001 |
| `test_cli.py` | 7 | REQ-MOMO-002 |
| `test_config.py` | 18 | REQ-MOMO-003 |
| `test_schema.py` | 23 | REQ-MOMO-003 |
| `test_bundles.py` | 15 | REQ-MOMO-004 |
| `test_portability.py` | 4 | REQ-MOMO-004 |
| `test_processes.py` | 21 | REQ-MOMO-005 |
| `test_ledger.py` | 22 | REQ-MOMO-006 |
| `test_runner.py` | 22 | REQ-MOMO-007 |
| `test_adapters.py` | 17 | REQ-MOMO-008 |
| `test_render.py` | 17 | REQ-MOMO-009 |
| `test_comments.py` | 27 | REQ-MOMO-010 |
| `test_skill.py` | 6 | REQ-MOMO-011 |
| `test_installation.py` | 4 | REQ-MOMO-002, REQ-MOMO-012 |
| `test_e2e.py` | 1 | REQ-MOMO-012 |
| `test_handoff.py` | 2 | REQ-MOMO-012, REQ-MOMO-013 |

`test_coverage.py` fails the build if any SPEC requirement lacks a marked test.

## End-to-end certification (`test_e2e.py`)

One plan driven through 41 separate CLI processes: catalog `planning-review` rejected the first
candidate (red-team `revise`), the definition was revised and re-frozen, a second review run
passed and a human approved it. The product run expanded the `research` subprocess (refine
arm skipped by the gateway; the citation check passed with 2 sources), ran a script step inside
the bound target checkout, survived a session that died holding a claim (fresh process
`resume` → interrupted → human `recover`), and an acpx background attempt that crashed
(interrupted, never relaunched, recovered, then succeeded). The bundle was then copied
elsewhere, the original project, config and cache deleted, and the run finished with
`uv run --offline`: digest and approval unchanged, release gate approved, `completed`.
18 attempts; every product node `succeeded` or `skipped`.

## Requirement evidence

| Requirement | Evidence |
| :-- | :-- |
| REQ-MOMO-001 | `docs/validation/target-binding.md` written first; SPEC, architecture, OKF profile and matrix; coverage gate green |
| REQ-MOMO-002 | entry script on 3.13 and 3.12; uvx parity; real `skills` install; no Rust/beads references |
| REQ-MOMO-003 | precedence, provenance, XDG, root detection, strict schemas, duplicate keys, ignored cache |
| REQ-MOMO-004 | closure freeze with digests, tamper and symlink detection, relocation without sources, approval staleness |
| REQ-MOMO-005 | namespaced expansion, typed params, selected-path skip/join, cycle and mixed-join rejection, catalog replacement |
| REQ-MOMO-006 | 3-process writers (no lost update), 6-way claim race, SIGKILL during writes and after claim |
| REQ-MOMO-007 | typed decisions, human-only gates, preapproval eligibility, locked digest, successor, bounded rework |
| REQ-MOMO-008 | shared packet; command timeout; acpx receipt, status, cancel, crash; agent controller |
| REQ-MOMO-009 | SVG topology parsed back equals the graph; accessibility; escaping; no script execution |
| REQ-MOMO-010 | browser Save → disk, reload, restart, re-render, stale save keeps draft, hostile input, read-only file |
| REQ-MOMO-011 | lifecycle sections; every documented command parses against the real CLI |
| REQ-MOMO-012 | this document; installation and e2e tests |
| REQ-MOMO-013 | `docs/handoff.md` |

## Skipped or unverified

- **Live acpx run — not executed.** acpx 0.22.0 is installed, but a live run spends paid model
  calls and the launch did not authorize that. All acpx behaviour is certified against the
  deterministic fake in `tests/fixtures/fake_acpx.py`; the real CLI's flags were checked
  against its `--help` output. Live behaviour (agent writes its result, `status` output
  format, cooperative `cancel`) is **unverified**.
- **Live command-adapter harness — not executed** for the same reason; certified with
  `tests/fixtures/fake_harness.py`.
- **Authenticated private install** (`npx skills add dixson3/momotron --skill momotron`) and
  `uvx --from git+https://github.com/dixson3/momotron` — not run: nothing has been pushed to
  the private origin (publishing is not authorized).
- **Conditional skips:** browser tests skip only if neither Playwright Chromium nor Chrome
  launches; installation tests skip only without `npx`. Neither skipped in the runs above.
- **Intermittent browser-test failure — root cause found and fixed.** Earlier runs showed rare,
  non-reproducing failures in `test_comments.py`'s browser tests. The completion re-check during
  landing caught it with its message: the served page's Content-Security-Policy (correctly)
  forbids `'unsafe-eval'`, and the tests waited with `page.wait_for_function("<js string>")`,
  which Playwright evaluates with `eval` — so the wait failed whenever its first poll did not
  already see the final status. A test-harness defect, not a product defect: the waits now use
  `expect(locator).to_have_text(...)`, which does not run inside the page's CSP. After the fix:
  15/15 isolated browser runs, then the full suite 210 passed twice on Python 3.13 and once on
  3.12, ruff clean. A separate real defect found the same way was fixed during execution:
  socketserver's default listen backlog (5) reset concurrent comment saves;
  `ReviewServer.request_queue_size = 128`.
- **Earlier 15-run background loop** overlapped development and had 3 failures: the browser
  flake above, a uvx-parity failure from a stale uvx wheel cache during a source edit (fixed
  with `--no-cache` and documented), and the coverage gate before REQ-MOMO-013's tests existed.
