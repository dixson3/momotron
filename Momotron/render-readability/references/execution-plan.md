# Execution plan

Status: approved by James Dixson. Projection attempt 1 exited without a result after mistaking its own dispatch process for a concurrent worker. Momotron marked it interrupted; partial code is preserved. Recovery is awaiting the operator. See `references/projection-interruption.md`.

1. **Projections:** derive process-instance hierarchy, vertical layouts, complete decision paths and contextual completion labels without changing executable graphs.
2. **Integration:** make product views prominent, expose process details accessibly, preserve comments/status/navigation/downloads, and update the skill documentation.
3. **Independent acceptance:** inspect browser evidence and run the full suite and lint; unresolved acceptance failures block completion.

Plan: `plan.yaml`. Implementation boundaries and acceptance details: `plan-assets/render-contract.md`. Source issue: `references/issue-1.md`.

Workers and decision controllers use acpx Pi sessions pinned to `magpie/claude/claude-opus-5-5`. Worker sessions are attempt-scoped; controller decisions are validated by Momotron. No code commits, push, deployment, live trial or issue closure are included. Plan bookkeeping is committed separately.
