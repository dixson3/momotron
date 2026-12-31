# SPEC-006 · Supervision

Requirements: REQ-MOMO-026, REQ-MOMO-027, REQ-MOMO-028

[Decisions and executable checks](../requirements-matrix.md#req-momo-026)

Use [registration and environment](../local-supervision.md#start-with-one-project) and [control and recovery](../local-supervision.md#operate-and-recover) as the command contract. Opt in with an explicit native run, project, workspace, revision and pinned site, adapter and settings. Registration returns an ID. Reject agent mode, conflicting ownership, copied projects and mismatched workspaces. Unregistered execution remains available. Adopt a live matching native controller only with valid ownership evidence. Adoption spends no replacement budget. Missing or ambiguous process identity requires inspection.

The local SQLite registry discovers runs and caches observations. Read desired state, generation, reservations and restart history from run-local supervision.json. PIM holds decisions and accepted attempts. Fence every launch, tool, worker and submission against current authority. Suspend blocks new effects, drain settles the current dispatch, stop revokes authority and hard stop attempts bounded cleanup. Check surviving processes and writers before resume. Unregister only when settled. Service shutdown inventories joined, detached and unknown processes.

Serve once observes only. Default polling takes 30 seconds, probes have five seconds and startup has 30 seconds. Require safe replacement evidence. Three replacements per 1,800 seconds use delays of 5, 30 and 120 seconds with up to 10% jitter. Preserve restart history across service restarts. Review the latest escalation and wait for budget before rearming. Wake only on the complete matching decision set. Revision requests, uncertain dispatch and stale answers require intervention. Keep private service files outside portable copies. Offline verification needs no registry. See [public recovery evidence](../validation/local-supervision.md).

## Decision and test lookup

- [REQ-MOMO-026 · Register and inspect native service ownership](../requirements-matrix.md#req-momo-026) · [ADR-022](../adr/0022-supervise-registered-native-runs-locally.md)
- [REQ-MOMO-027 · Limit restarts and wake only eligible decisions](../requirements-matrix.md#req-momo-027) · [ADR-022](../adr/0022-supervise-registered-native-runs-locally.md)
- [REQ-MOMO-028 · Recheck service authority at protected effects](../requirements-matrix.md#req-momo-028) · [ADR-022](../adr/0022-supervise-registered-native-runs-locally.md)

## Inspect a registration

Run `momotron service inspect "$id"` before acting on a cached report. A newly selected run supersedes the registered ID. Check the latest run, credential references and binding site again. For adoption compare the running controller with its protocol 1 receipt, executable identity, worker deadline, adapter, model, workspace, run and store UUID. A pre-service launch without the capability mark lacks sufficient provenance. Use `--require-linked-worktree` at registration to demand [linked identity](checkout.md).

Default worker timeout is 1,800 seconds. An event can bring the poll forward. Treat late or reordered events as hints. Reconcile a surviving worker and its pending result before replacing a lost controller. A complete human answer set may wake the matching generation. An optional knowledge wait also requires the current sealed foreground reply. A revision request requires operator action. If startup loses its receipt, keep the reservation for inspection. Review `restart-limit` with the latest evidence ID after the window allows a restart. A hard stop requires inspecting descendants and any remaining writers. Use the [service command table](../local-supervision.md#operate-and-recover) to resume and unregister.

`graph publish` omits `supervision.json` and `service-home/` from the archive. Verify the copied archive without the original service. A separate registry and cached observations cannot restore authority from that archive.
