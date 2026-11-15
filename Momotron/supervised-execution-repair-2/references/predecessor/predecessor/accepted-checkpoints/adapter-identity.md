# Checkpoint: adapter-identity (product:adapter-identity#1)

## Changes
- sessions.py (new): `ensure_bundle_uid`, `session_identity` (hash of bundle uid, location, group, role, generation; default policy fresh-per-attempt, group = attempt), `native_view` (bounded projection of `acpx sessions show --format json`), `plan_selection` / `acknowledged` (validate model/config against advertised options; re-read to confirm).
- adapters_ext.py: AcpxAdapter records identity + effective policy (with config provenance) in the launch-intent transaction; records native IDs after `sessions new`; applies `acpx set` only for advertised values and prompts only after acknowledgement; known pre-prompt failure on any selection problem (session closed best-effort); probe ignores receipts from another host; status/cancel classify the session as verified/unverified/replaced/missing and never cancel a replaced or missing session by name. Removed sanitized-attempt `session_name`.
- adapters.py / verbs_run.py: config provenance passed to adapters.
- schema.py: `acpx.model` (string), `acpx.config` (string→string map).
- tests/fixtures/fake_acpx.py: stateful sessions (new/show/close), `set`, failure knobs.
- tests/test_acpx_sessions.py (new, 17 tests): identical-sanitizing IDs; identity dimensions; two bundles in one checkout with targeted cancel; replaced session not cancelled; missing session reported; foreign-host receipt; default model not claimed acknowledged + provenance; advertised model acknowledged before prompt; 7 unsupported-selection cases with no prompt and no fallback; show unavailable without selection; config schema.
- tests/test_adapters.py: session-name assertions read from the receipt.
- SPEC.md 008.d1 + amendment log; README acpx section; docs/architecture.md "Adapter session identity".

## Commands (actual exit codes)
- `uv run pytest -q tests/test_acpx_sessions.py` x3: exit 0, 17 passed each (flake check after fixing a log-read race in one test)
- `uv run pytest -q tests/test_acpx_sessions.py tests/test_adapters.py tests/test_schema.py`: exit 0, 57 passed (check-adapter-identity.log)
- `uv run pytest -q`: exit 0, 294 passed (full-suite.log)
- `uv run ruff check skills tests`: exit 0 (ruff.log)
- post-docs targeted rerun: see post-docs-check.log

## Unresolved / limitations
- Verified only against the deterministic fake acpx; real `acpx sessions show` field names (acpSessionId, acpxRecordId, acpx.config_options) were confirmed read-only against an existing local session record, but no live set/prompt was run.
- `agent_session_id` is recorded only if acpx reports it; the installed acpx 0.22.0 did not expose a separate native ID.
- Session reuse is not enabled (default fresh-per-attempt only), as the node requires.

## Next
safety-acceptance: fresh independent reviewer, read-only source authority.
