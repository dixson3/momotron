# 0014 — Replace absolute bases in published graph runs

**ADR-014 · Accepted and implemented · Python CLI.** Migrated from `99b23b1` (original date unknown where unstated).

Requirements: REQ-MOMO-019

New runs tokenize process and guidance paths before pinning the inputs manifest digest. Policy
sources use the same token notation before entering the journal. The controller and worker
run in separate processes and use absolute paths for live handover. Maintaining both a
portable packet and a live packet would require changes to every packet writer and reader.
acpx could still echo the live paths in its output.

Publish replaces known bases in the same files it checks for credentials. It stages the
original digest and the information needed for a retry before rewriting a file. Verification
checks the published bytes and can trace an evidence reference to its original digest. Publish
reports remaining paths in indexed files and the graph export. The archive retains the bytes
of the pinned inputs and exported journal.


Migration mapping (2026-12-31). Record and verify portable runs.

## Contract and evidence

[publication](../specs/publication.md)

- [Record and verify portable runs](../requirements-matrix.md#req-momo-019)

Related decisions · [ADR-015](0015-scan-credential-patterns-and-share-a-separate-edn-snapshot.md)

Source history for the migrated text (Git blame at the migration base) · `c107f6351a`.
