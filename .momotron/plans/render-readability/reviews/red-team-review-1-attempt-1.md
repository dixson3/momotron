---
type: Review
okf_spec: MOMOTRON-PLAN
description: Independent red-team review of the render-readability plan (attempt review-1:review/red-team#1).
---
# Red-team review

Verdict: **pass** (no BLOCKING concerns)

Inputs read: `plan.yaml`, `plan-assets/render-contract.md`, `plan-assets/roles/worker.md`,
`plan-assets/roles/reviewer.md`, `references/issue-1.md`, `references/request.md`,
`references/execution-plan.md`, `context.md`, and the conformance pass
`reviews/conformance-20261116T045741118461Z.md` (0 concerns, pass). Repository facts were checked
read-only at `/Users/james/workspace/dixson3/momotron` (HEAD `357c76c`).

## Verified

- Every file a step or check names exists in the repository: the four test modules,
  `diagram_sources.py`, `graph.py`, `diagrams.py`, `render.py`, `assets/render.js`, `assets/render.css`, and
  the five documentation files.
- `uv run python -c 'import momotron_lib'` resolves to the repository source
  (`skills/momotron/scripts/momotron_lib`). `skill_root()` returns `skills/momotron`, so tests and
  `uv run momotron render` exercise the edited renderer and assets, not a stale packaged copy.
- Playwright is importable in the project environment.
- The plan has no irreversible or outward-facing action. Commits, pushes, GitHub writes, deployment and
  live trials are excluded in `plan.yaml` `scope.exclude`, contract section 7, and both role files. No
  step resolves a human gate. Product execution waits on the review's approval gate
  (`references/execution-plan.md`).
- Work is bounded: three sequential steps, `rework.max_cycles` 2/2/1, and check timeouts.
- The conformance pass raised nothing to carry forward.
- Issue acceptance criteria map onto C1–C7. Execution-semantics boundaries (`Graph.is_branching()`,
  `planning._advance()` revision budget, ledger) are stated in contract sections 3 and 5. Contract section 3
  matches the current code: `graph.py:93-95` and the `revision-requested` handling in `planning.py`
  (`new_round` / `revision-exhausted`).

## Concerns

| id | class | severity | evidence | consequence | minimum fix |
| :-- | :-- | :-- | :-- | :-- | :-- |
| RT1 | NONBLOCKING | medium | `plan.yaml` `steps[integration].checks[renderer-and-comments]` runs `pytest -q`; `tests/conftest.py:49-62` calls `pytest.importorskip("playwright.sync_api")` and `pytest.skip(...)` when no browser launches. | If no browser can launch, the integration check passes with every browser test skipped. `-q` does not list skip reasons, so the step can succeed without browser evidence. The acceptance reviewer is an independent backstop: `plan.yaml` `steps[acceptance].description` and `roles/reviewer.md` require real browser geometry and screenshots. | Add `-rs` to the integration and acceptance pytest argv, or have the integration worker report the count of skipped browser tests. The acceptance reviewer should treat a skipped browser suite as unverified, not as a pass. |
| RT2 | NONBLOCKING | low | `steps[projections].checks[projection-and-render-regressions]` runs pre-existing test files only. | The check passes without the new projection regressions the step description requires. Controller acceptance and final acceptance (contract section 6) inspect for them. | The worker lists the new test names in `projection-regressions`; the controller confirms they exist before accepting. |
| RT3 | NONBLOCKING | medium | The bundle lives inside the bound repo (`Momotron/render-readability/`). Contract section 7: "Primary-side plan bookkeeping is committed as it changes". Workers leave application changes uncommitted in the same working tree (`roles/worker.md`). `steps[acceptance]` says "inspect the final diff" without naming a baseline. | A bookkeeping commit made with `git commit -a` or `git add -A` would include renderer code in a plan commit. That breaks "no application commits" and moves the baseline the acceptance reviewer diffs against. | Stage only bundle paths for bookkeeping commits (`git add Momotron/render-readability`). Name the acceptance baseline, e.g. `git diff 357c76c -- . ':!Momotron/'` plus untracked files outside the bundle. |
| RT4 | DEFERRED | low | C2 and contract section 2: "intelligible without traversing a 4000px horizontal strip". | Readability is partly a judgement call; a worker could satisfy the letter (width under 4000px) with a still-unreadable layout. | Deferred to the acceptance task (screenshots at a 1440px viewport plus a mobile check) and the human approval gate. No plan change. |
| RT5 | NONBLOCKING | low | Contract section 7 and `references/execution-plan.md` pin the harness-specific model ID `magpie/claude/claude-opus-5-5`; `context.md` records host `d3-mbp-m5.local`, Python 3.13.11. | A cold reader on another harness may not resolve that model ID. The `repo` binding is supplied at execution, so paths are portable. | None required. Optionally note that the model ID is an operator choice for this harness. |

## Route

No BLOCKING concern. `outputs.route = pass`.
