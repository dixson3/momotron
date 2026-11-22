# mount — accepted

- Commit: pim 01ddf91 "Add content-addressed definition mounts"
- Contract: ADR 0015 (`pim graph mount FILE --as NAME`, `graph mounts`; Python `Pim.graph_mount`/`graph_mounts`; Node verbs `graph_mount`/`graph_mounts`)
- Acceptance tests:
  - Load A, B, A; A present once: crates/pim-app/tests/mount.rs `load_a_b_a_into_a_nonempty_store_keeps_a_once`; crates/pim-cli/tests/mount_cli.rs; crates/pim-py/tests/test_mount.py
  - Conflicts without partial writes: `conflicting_bindings_are_refused_without_partial_writes` (journal + _config/work/reviews unchanged; CLI graph export byte-identical)
  - Export/import round trip: `mount_a_b_a_conflict_and_round_trip_through_graph_export`
  - Run of A survives mounting B: `a_run_of_revision_a_survives_mounting_revision_b`
- Controller gates (independent): fmt OK; clippy -D warnings OK; cargo test --workspace 101 suites / 804 passed / 0 failed; pytest crates/pim-py/tests 37 passed
- Gaps: no injected mid-transaction failure test (relies on Context::transact); label edits can damage a mount record (reported, not repaired); Node has only generic verb access.
