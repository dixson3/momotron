# Baseline before implementation (controller)

- Commit: 70c6f93 (plan as approved) — instance recorded at a57f3ff
- pim: `pim --json capabilities` → contract pim-plan-contract v1 (compatible [1]); source_revision a143f3a980f1e2f594de1df7fd44666b4bf3016d; manifest sha256 f18f07e013b3b5c8284b4a395896a89812b850c8964e75f92b877e53fd216680; capabilities attempt_identity@1, export_restore@1, graph_mount@1, guarded_close@2, invoke@2, offline_inspection@1, repeat_rounds@1, run_cancel@1, run_outcomes@1. `~/.cargo/bin/pim` execs releases/a143f3a980f1/pim-cli/bin/pim.
- Normal-entry binding discovery: `~/.config/momotron/config.json` sets `pim.site` = ~/.local/share/pim/releases/a143f3a980f1/pim-py/site. With MOMOTRON_PIM_* unset, `config.resolve()` + `pim_backend.binding(cfg_values=...)` loads that site's `pim/__init__.py` and reports the same manifest sha256 and source_revision.
- Command: `MOMOTRON_PIM_SITE=$HOME/.local/share/pim/releases/a143f3a980f1/pim-py/site MOMOTRON_PIM_REQUIRE=1 uv run pytest -q -p no:cacheprovider` → exit 1, **5 failed, 513 passed** (194.68s).
  - test_pim_backend.py::test_resume_after_freeze_to_sqlite (known, pre-existing; expects plan.db)
  - test_pim_parity.py::test_process_retries_are_bounded (known; ADR 0017 outcome)
  - test_pim_submit_contract.py::test_process_tampered_checks_cannot_bypass_failing_check_then_exhausts (known; ADR 0017)
  - test_pim_coordination.py::test_takeover_that_exhausts_the_pim_budget_says_blocked (known; ADR 0017)
  - test_pim_coordination.py::test_importable_pim_without_document_api_falls_back_to_the_checkout (new against the installed release: test derives checkout as site.parents[2], valid only for a checkout build). Assigned to layout.
