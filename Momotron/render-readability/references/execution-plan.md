# Execution plan

Status: approved by James Dixson. Projection attempt 1 is preserved as interrupted; the operator-authorized retry was accepted. Integration is running in a fresh Opus 5.5 session. The driver now explicitly submits completed results before controller decisions; see `references/background-submit-observation.md`.

1. **Projections:** derive process-instance hierarchy, vertical layouts, complete decision paths and contextual completion labels without changing executable graphs.
2. **Integration:** make product views prominent, expose process details accessibly, preserve comments/status/navigation/downloads, and update the skill documentation.
3. **Independent acceptance:** inspect browser evidence and run the full suite and lint; unresolved acceptance failures block completion.

Plan: `plan.yaml`. Implementation boundaries and acceptance details: `plan-assets/render-contract.md`. Source issue: `references/issue-1.md`.

Workers and decision controllers use acpx Pi sessions pinned to `magpie/claude/claude-opus-5-5`. Worker sessions are attempt-scoped; controller decisions are validated by Momotron. No code commits, push, deployment, live trial or issue closure are included. Plan bookkeeping is committed separately.
