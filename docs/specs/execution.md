# SPEC-001 · Execution

Requirements: REQ-MOMO-001, REQ-MOMO-002, REQ-MOMO-003, REQ-MOMO-004, REQ-MOMO-005, REQ-MOMO-006, REQ-MOMO-007, REQ-MOMO-008, REQ-MOMO-011, REQ-MOMO-012, REQ-MOMO-013, REQ-MOMO-029, REQ-MOMO-030

[Decisions and executable checks](../requirements-matrix.md#req-momo-001)

Use [plan selection](../graph-runtime.md#plan-selection), [identifier allocation](../graph-runtime.md#generated-plan-identifiers), [layout](../graph-runtime.md#layout), [policy resolution](../graph-runtime.md#policy-adr-and-documentation-hooks) and [start](../graph-runtime.md#start) as the input and storage contract. A selected EDN revision, policy, process definitions and project configuration produce a pinned run directory and PIM store. Validate aliases and templates before allocation. Git worktrees share durable counters per logical project. Failed writes can consume numbers. Never recycle a reservation or fall back to local allocation on damaged Git metadata.

Resolve selected hooks against the sealed revision. Reject conflicting selections, stale seals and missing parameters. A failed hook blocks its owner. Use [controller selection](../graph-runtime.md#controller-selection-and-operator-flow) for the version 1 launch contract. Native is the default, agent mode uses a separate controller session. Pin the mode and protocol on first launch. A ready receipt establishes startup only. Accept a matching worker reply after writer release and [format declared outputs](../graph-runtime.md#formatting-declared-artifacts) before hashing. PIM contract 3 selects EDN by default and supports Ladybug through project configuration. Check the selected binding before dispatch.

## Decision and test lookup

- [REQ-MOMO-001 · Check the requirement map against test markers](../requirements-matrix.md#req-momo-001) · [ADR-001](../adr/0001-trace-behavior-to-executable-evidence.md)
- [REQ-MOMO-002 · Install the CLI and bundled resources](../requirements-matrix.md#req-momo-002) · [ADR-002](../adr/0002-package-the-cli-and-skill-resources-together.md)
- [REQ-MOMO-003 · Freeze configuration and source inputs](../requirements-matrix.md#req-momo-003) · [ADR-003](../adr/0003-pin-the-inputs-of-each-run.md), [ADR-011](../adr/0011-use-the-pim-document-api-for-durable-graph-execution.md)
- [REQ-MOMO-004 · Resolve graph layout and dependencies](../requirements-matrix.md#req-momo-004) · [ADR-003](../adr/0003-pin-the-inputs-of-each-run.md), [ADR-006](../adr/0006-bind-review-to-an-identifiable-plan-revision.md)
- [REQ-MOMO-005 · Recover durable graph progress](../requirements-matrix.md#req-momo-005) · [ADR-004](../adr/0004-let-graph-dependencies-determine-readiness.md), [ADR-011](../adr/0011-use-the-pim-document-api-for-durable-graph-execution.md), [ADR-015](../adr/0015-scan-credential-patterns-and-share-a-separate-edn-snapshot.md)
- [REQ-MOMO-006 · Record ledger evidence](../requirements-matrix.md#req-momo-006) · [ADR-005](../adr/0005-persist-attempts-and-results-before-acknowledging-them.md), [ADR-011](../adr/0011-use-the-pim-document-api-for-durable-graph-execution.md)
- [REQ-MOMO-007 · Replay graph commands through PIM](../requirements-matrix.md#req-momo-007) · [ADR-005](../adr/0005-persist-attempts-and-results-before-acknowledging-them.md), [ADR-006](../adr/0006-bind-review-to-an-identifiable-plan-revision.md), [ADR-011](../adr/0011-use-the-pim-document-api-for-durable-graph-execution.md), [ADR-015](../adr/0015-scan-credential-patterns-and-share-a-separate-edn-snapshot.md)
- [REQ-MOMO-008 · Execute under the selected controller](../requirements-matrix.md#req-momo-008) · [ADR-007](../adr/0007-pin-the-controller-protocol-and-scope-sessions-to-a-run.md), [ADR-011](../adr/0011-use-the-pim-document-api-for-durable-graph-execution.md), [ADR-013](../adr/0013-format-declared-artifacts-when-a-result-is-accepted.md)
- [REQ-MOMO-011 · Expose skill instructions](../requirements-matrix.md#req-momo-011) · [ADR-002](../adr/0002-package-the-cli-and-skill-resources-together.md)
- [REQ-MOMO-012 · Exercise packaged workflows](../requirements-matrix.md#req-momo-012) · [ADR-001](../adr/0001-trace-behavior-to-executable-evidence.md)
- [REQ-MOMO-013 · Deliver handoff evidence](../requirements-matrix.md#req-momo-013) · [ADR-001](../adr/0001-trace-behavior-to-executable-evidence.md)
- [REQ-MOMO-029 · Resolve policy selection and enforce hooks](../requirements-matrix.md#req-momo-029) · [ADR-006](../adr/0006-bind-review-to-an-identifiable-plan-revision.md)
- [REQ-MOMO-030 · Allocate unique plan aliases across checkouts](../requirements-matrix.md#req-momo-030) · [ADR-003](../adr/0003-pin-the-inputs-of-each-run.md)
