# Independent acceptance — render-readability (issue 1)

Verdict: **pass**. No BLOCKING findings. NONBLOCKING and DEFERRED findings are listed below.

All evidence is in `evidence/`. Rendering used copies of bundles or scratch fixtures. No source
bundle, frozen definition, approval record, ledger or other attempt was written. No human gate
was resolved.

## Fixtures

| Name | Source | Purpose |
| :-- | :-- | :-- |
| default-planning | copy of `blog-voice/Momotron/consolidate-prosevoice` (the issue-1 fixture) | default nested planning workflow, a revision round, the review |
| this-plan | copy of this bundle (`render-readability`) | product view plus review |
| repeated | `evidence/build_repeated_fixture.py` (new, independent of the integration tests) | process `stage` used 3 times, with nested process `check` used twice inside each (9 child instances); gates `midgate` (approve/reject, plain edge) and `release` (approve/reject/defer, sink); partially executed with the public runner and stopped at a human gate |

## Commands (actual)

- `uv run python skills/momotron/scripts/momotron.py render --project <copy> <copy> --out <scratch>.html`
  for each fixture. Every bundle file except plan.html was hashed before and after each render.
  Result: **unchanged** for all three (266, 91 and 41 files). See `evidence/render-commands.log`.
- `uv run python evidence/structural_check.py <3 bundles>` → exit 0, no problems (`evidence/structural.json`).
- `uv run python evidence/browser_acceptance.py ...` → real Chrome 157 (installed-Chrome
  fallback, the same as `tests/conftest.py`; the bundled Playwright Chromium is not installed),
  file:// pages, every non-file request aborted and logged
  (`evidence/browser-*.json`, 34 screenshots, `evidence/downloads/`).
- `evidence/space_repro*.py`, `download_probe.py`, `download_single.py`, `hash_reveal.py` were
  diagnostic follow-ups (see C5).
- `uv run python evidence/comment_persistence.py <fresh copy of the default-planning bundle>`
  (`evidence/comment-persistence.json`).
- `uv run pytest -q tests/test_native_diagrams.py tests/test_render.py tests/test_comments.py tests/test_diagram_backend.py`
  → **100 passed** (`evidence/focused-tests.log`).
- The full suite (`uv run pytest -q`) and `ruff check .` were **not run here**. They are the
  runner's acceptance checks after submission, as the packet assigns.

## Criteria

**C1: instance boundaries, entry and completion, distinct repeats. PASS.**
The default planning workflow renders a `planning` root and four child panels (scope,
investigate, draft, review). Revision renders a root plus a review child. Each panel shows
"Within: …", "Enter <title>" and "<title> complete — return to <parent>". The repeated fixture
renders 9 distinct child views (`product--v1..v9`). Repeats are distinguished by their ancestry
("Within: Product plan › Beta stage") and by exit labels ("Second check complete — return to
Alpha stage"). The structural check confirms that each canonical node and edge appears in
exactly one view.

**C2: top-to-bottom overview, bounded readable views. PASS.**
The overview is `flowchart TB`, and the downloaded `overview.mmd` starts with that line.
Section order: Plan → Product → "Planning, revision and review detail". Native SVG sizes at
1440px are below. All are at scale 1.0 with an 11px minimum on-screen font, so readability was
not obtained by shrinking text.

| View | Baseline (w) | Now (w × h) |
| :-- | --: | --: |
| Initial planning | 4940 | 306 × 976 (root); widest child 454 × 838 |
| Revision | 1940 | 306 × 826; child 268 × 386 |
| Review | 1940 | 736 × 1276 |
| Product (this plan) | 1355 | 266 × 556 |

Document scrollWidth equals the viewport at both 1440 and 390 in every fixture. At 390px, the
views wider than the screen (planning scope 454, review 736, repeated product 714) scroll
inside their own container. No label/shape or label/label overlaps were measured, and no
node-centre click was intercepted, in any view at either width.

**C3: all declared outcomes; display-only helpers; routing diamonds. PASS.**
Structural check: every declared outcome of every gate and gateway is a displayed exit label.
Routers exist only with 2 or more displayed exits; single-path gates get no diamond. Synthetic
IDs are never canonical. Examples: `scope-approval` approve → "Planning scope complete — return
to Planning", reject → "Rejected — planning round stops; operator action required"; review
approval reject → "Rejected — review ends; operator action required"; sink gate `release`
reject/defer → terminal paths, approve → "Implementation complete". In the browser, synthetic
terminals have `pointer-events: none`, and clicking one does not change the comment target. The
count of clickable synthetic elements other than subprocess links is 0 in every view.

**C4: contextual labels; revise wording. PASS.**
Subprocess, review ("Review outcome returned"), approval ("approve — review approved") and
product ("Implementation complete") completions are distinct. The review shows "Revision
requested — review ends" and a note that the review never edits the plan and that planning
decides whether a budgeted revision round follows. `PLANNING_NOTE` was checked against
`planning._advance` and `round_outcome`: revision-requested starts a new round only while
`remaining_rounds > 0`, otherwise `revision-exhausted`; no review yields `stopped`. The added doc
lines contain no claim that every round needs fresh authorization and no automatic edit loop.

**C5: details, navigation, statuses, selected paths, comments, downloads. PASS.**
- Collapsed subprocess shape: Enter, Space and mouse click each open the child panel, and focus
  moves to its summary. Space initially appeared to fail; `space_repro2` showed that my selector
  had matched the nav `<a>` link, which has no Space handler. On the SVG shape, Space works.
- The nav link opens nested ancestors. Opening a file:// URL at `#node-<id>` for a node inside a
  collapsed panel reveals, focuses and selects it, in both the default-planning and repeated
  fixtures.
- Click selection and keyboard Space selection of BPMN nodes, and keyboard Enter on an overview
  node, all set the canonical ID as the details and comment target.
- Status overlays: active and inactive flows match the ledger. Examples: review revise branch
  inactive and pass active; repeated fixture alpha/beta succeeded and gamma pending, with no
  active flows.
- Comments: through `momotron serve` (loopback, token), a comment was saved on the nested node
  `planning/scope/capture` ("Saved to disk (revision 1)"). It survived `render.render()` with 0
  orphans, appears in file:// mode, and the served page made no external requests.
- Downloads: every view button downloads `<slug>.bpmn`, which parses with
  `isExecutable="false"`, and the overview downloads `overview.mmd`. That is 10 views for
  default-planning and 12 for repeated.

**C6: offline, no scripts, no mutation. PASS.**
0 external requests and 0 console errors on all fixtures. The HTML contains no http(s)
`src`/`href`, fetch or import, and bpmn.io attribution is present. Bundle bytes were unchanged
across every render. The diff touches only presentation modules (`diagram_views.py` is new;
`diagram_sources.py`, `diagrams.py` and `render.py` changed). `graph.py`, `runner.py`,
`planning.py` and `ledger.py` are unmodified. The only non-plan.html file that changed in the
served-comment run was `execution/.html.lock`, which is created by the existing
`serve.save_comment` lock and is not caused by rendering.

**C7: tests, lint, browser, docs. PASS for what this node can verify.**
Focused tests: 100 passed. Independent browser acceptance: above. Docs: 59 added lines across
README, SPEC, architecture, SKILL.md and diagrams.md. They cover TB orientation, display-only
terminals and helpers, and the budgeted-revision distinction, consistent with the code. The full
suite and lint are left to the runner checks.

## Findings

- **NONBLOCKING:** In the review view, the dashed "Revision requested — review ends" flow runs
  under the approval router and passes the `reject` label. No overlap was measured, but the
  `reject` label sits close to that path and could be misread at a glance (see
  `screenshots/default-planning-1440-view-review.png`).
- **NONBLOCKING:** A gate whose only continuation is a plain edge (fixture `midgate`) is labelled
  "after any decision". This is accurate: `edge_status` treats non-branching gate edges as active
  for any selection. The declared outcomes (approve/reject) appear in the details panel, not on
  the flow.
- **NONBLOCKING:** At 390px, the review (736px) and wider product/planning views need horizontal
  scrolling inside their panels. The contract allows this where needed.
- **DEFERRED (environment):** Chrome stops delivering automatic downloads after about 10 from one
  page. All downloads succeed on fresh pages. This is browser behavior, not an implementation
  defect.

## Not verified / limitations

- Full test suite and Ruff (runner checks).
- Bundled Playwright Chromium (absent); installed Chrome 157 was used.
- Hostile-label escaping was not re-exercised in a new fixture. It is covered by the existing
  `test_hostile_text_is_escaped_everywhere` in the focused run.
- A live gate rejection was not driven (doing so would require resolving a human gate). Terminal
  and selected-path wording was checked against code and recorded states.
- Side effect outside the repo: an early `uv run --active` call installed 9 packages into the uv
  cache environment. No repository or bundle file was affected.
