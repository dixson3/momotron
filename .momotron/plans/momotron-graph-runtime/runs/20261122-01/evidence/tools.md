# tools — accepted

- Commit: 117bc11 "Dispatch bundled, digest-pinned tool and agent steps with attempt identity"
- Worker: momotron-graph-worker (acpx, claude-opus-5-5), brief /tmp/momotron-controller/briefs/tools.md. The worker turn ended with acpx `TIMEOUT: Timed out after 7200000ms` while its final full-suite run was backgrounded; no worker report was produced. The controller verified the working tree independently (below) instead of relying on a report.
- Delivered: `momotron_lib/graph_tools.py`; bundled registry `skills/momotron/tools/registry.json` with `adr-index-check` (read-only) and `index-entry` (write; operation key + `--check` postcondition) PEP 723 scripts; registry and script digests pinned in run inputs (`graph_layout.py`); packaged in the wheel (`pyproject.toml`) and the installed skill tree (`tests/test_installation.py`); docs (graph-runtime.md, architecture.md, README, SKILL.md).

## Acceptance → tests (tests/test_graph_tools.py, real binding)
| Clause | Tests | Result |
| :-- | :-- | :-- |
| Deterministic read-only check | test_deterministic_read_only_check_advances_with_identical_digests | pass |
| Idempotent write action | test_idempotent_write_survives_a_lost_acknowledgement (pim ack replayed, file unchanged, same digest); test_write_applied_but_never_submitted_is_not_applied_twice | pass |
| Stale result cannot advance | test_a_stale_result_is_rejected_and_does_not_advance (Momotron `stale-attempt`; pim `pim-stale-attempt`, `pim-unknown-attempt`, `pim-result-conflict`) | pass |
| Malformed result cannot advance | test_a_malformed_tool_output_fails_the_attempt; test_agent_with_inline_instructions_and_a_failed_report | pass |
| Unknown tool cannot advance | test_an_unknown_tool_is_rejected_before_execution; test_invalid_tool_arguments_are_rejected_before_execution[…] | pass |
| Failed check cannot advance | test_a_failing_tool_check_never_advances_and_exhausts_its_budget; test_a_failing_declared_check_fails_the_write_step | pass |
| Pinned digests / limits / agent packets | test_run_start_pins_the_bundled_tools; test_a_bundled_tool_that_no_longer_matches_its_pinned_digest_is_refused; test_output_limits_are_enforced_and_recorded; test_agent_step_packet_and_result_validation | pass |

## Controller verification
- `MOMOTRON_PIM_SITE=… MOMOTRON_PIM_REQUIRE=1 uv run pytest -q -p no:cacheprovider tests/test_graph_tools.py tests/test_graph_layout.py tests/test_installation.py` → exit 0, **34 passed** (77s); `pgrep -f pim-owner` → 0.
- Full suite `MOMOTRON_PIM_SITE=… MOMOTRON_PIM_REQUIRE=1 uv run pytest -q -p no:cacheprovider` → exit 1, **4 failed, 544 passed** (181s); failures are the 4 known ADR-0017/freeze tests.
- `uv run ruff check .` → exit 0; `ruff format --check` on new files → 5 files already formatted.
