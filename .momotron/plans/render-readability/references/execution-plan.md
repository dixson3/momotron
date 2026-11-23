# Execution plan

Status: **completed**. James Dixson approved the frozen plan and authorized recovery of the first interrupted projection attempt. The projection retry, integration and independent acceptance were accepted by the Opus 5.5 controller. Final explicit submission recorded **446 tests passed** and a clean Ruff check; active LSP checks confirmed all seven changed Python files clean. No BLOCKING acceptance findings remain. The first attempt and recovery history are preserved.

The background-resume check-recording limitation and explicit-submit workaround are documented in `references/background-submit-observation.md`. No execution-policy code was changed.

1. **Projections — accepted:** derive process-instance hierarchy, vertical layouts, complete decision paths and contextual completion labels without changing executable graphs.
2. **Integration — accepted:** make product views prominent, expose process details accessibly, preserve comments/status/navigation/downloads, and update the skill documentation.
3. **Independent acceptance — accepted:** three real/synthetic fixtures, desktop/mobile browser checks, comments and downloads; full test suite and lint passed. See `execution/attempts/product@acceptance#1/artifacts/acceptance.md`.

Plan: `plan.yaml`. Implementation boundaries and acceptance details: `plan-assets/render-contract.md`. Source issue: `references/issue-1.md`.

Workers and decision controllers use acpx Pi sessions pinned to `magpie/claude/claude-opus-5-5`. Worker sessions are attempt-scoped; controller decisions are validated by Momotron. No code commits, push, deployment, live trial or issue closure are included. Plan bookkeeping is committed separately.
