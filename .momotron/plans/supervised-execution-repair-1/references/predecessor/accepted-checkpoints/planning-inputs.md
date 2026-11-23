# Checkpoint: planning-inputs (product:planning-inputs#1)

## Changes
- verbs_plan.py: `--request` always literal (byte-exact, no path probing); `--request-file`; `argument-conflict`, `request-file-unreadable` JSON errors; warning when a literal names an existing file; `plan start --planning-binding NAME` and `--bind NAME=PATH`; envelope reports `planning_bindings`.
- planning.py: `binding_names()` derives planning bindings from frozen planning/revision workflow `executor.cwd` plus declared names; `declared_bindings` stored in planning state; request.md written verbatim.
- bundle.py: `parse_bindings` accepts planning names, rejects reserved (`bundle`, `process`) and duplicate names; `record_bindings` merges; clearer `binding-unknown` message.
- verbs_run.py: `--bind` on run/next/claim accepts planning names.
- runner.py: `write_scope()` / `permission_text()`; packets carry `write_scope`, `permissions`, `bindings`; instructions no longer say "never edit execution/"; `binding-stale` when a recorded path is not a directory here.
- adapters_ext.py: acpx and command adapters render one `render_prompt()` from the packet permissions; command adapter writes prompt.txt and supports `{prompt}`; Optional cfg narrowing.
- agents/worker.md, SKILL.md, README.md, SPEC.md (007.c1, 008.c, 014.a1, 014.a2, amendment log), docs/architecture.md updated.
- tests/test_planning_inputs.py (new, 10 tests): long Unicode/CRLF/tab request verbatim via CLI; file-looking literal stays literal with warning; request-file verbatim and JSON error paths; objective-only CLI start + `run --bind` with repository-bound investigator through draft publication; explicit `--planning-binding`; validation/precedence/collision/merge; relocation requires rebinding; planning stage/capture/review packet scopes; product command/acpx/current prompts identical; this bundle's implementation roles render scoped permissions.
- tests/test_e2e.py: request.md assertion updated for byte-exact storage.

## Commands (actual exit codes)
- baseline repro (repro-a2-binding.sh): long request exit 1 `File name too long`; `run --bind repo=` exit 2 `binding-unknown` (baseline-repro.log)
- post-fix repro: long request exit 0; default workflow still `binding-unknown` (correct: it declares no `repo`) (post-fix-repro.log)
- `uv run pytest -q tests/test_planning_inputs.py tests/test_skill.py tests/test_e2e.py`: exit 0, 18 passed (check-inputs-and-prompts.log)
- `uv run pytest -q`: exit 0, 277 passed (full-suite.log)
- `uv run ruff check skills tests`: exit 0 (ruff.log)
- rendered packet permissions for this bundle's roles: rendered-packet-permissions.txt

## Unresolved / limitations
- No live agent draft/revise trial was run (synthetic workers only); live acceptance of prompt obedience is out of scope until the authorized live evaluation.
- Frozen plan gives reviewer nodes `edit-working-dir`; read-only review relies on role text and reviewer launch permissions (recorded in reviews/execution-observations.md).
- Compatibility: request.md no longer gains a trailing newline; `--request <path>` no longer reads files.

## Next
adapter-identity: collision-safe session identities and acknowledged explicit models.
