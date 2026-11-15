# Evidence format

Evidence files are written under the executing attempt's artifact_dir; log references are relative to the evidence file and must exist beneath that directory. Use schema `supervised-execution-evidence/1`. Never copy credentials or raw environment dumps into logs. The verifier checks shape and required conditions, not truth: an independent reviewer and the human decision remain necessary.

For `acceptance.json`, include:

```json
{
  "schema": "supervised-execution-evidence/1",
  "summary": "What was independently verified and what remains uncertain",
  "verdict": "PASS",
  "independent_session": true,
  "findings": [],
  "checks": [
    {"argv": ["uv", "run", "pytest", "-q"], "exit_code": 0, "log": "pytest.log"}
  ]
}
```

Each finding, if present, has severity, evidence, impact and disposition. An independent acceptance PASS allows only resolved/nonblocking low or informational observations; unresolved medium/high findings require a failed result and explicit remediation. The reviewer must actually run/read the recorded checks. Add source revision or tree digest and test environment to the report summary/artifacts.

For `trial.json`, use the same schema/summary/checks, with verdict PASS, FAIL or INCONCLUSIVE; add `authorization_evidence`, `prompt_count`, `elapsed_seconds`, and `arms`. Each arm includes policy, status and reason, plus fixture IDs, model/provider acknowledgement, run/session identities, measurements and evidence references. Policies are `fresh-per-attempt`, `persistent-group`, and `bounded-group`; statuses are PASS, FAIL, INCONCLUSIVE or NOT_RUN. Missing runs need an honest reason. A trial PASS requires all arms to pass and no failed checks. A valid FAIL/INCONCLUSIVE report can complete evidence collection but cannot approve rollout.

Document all observed limits including prompt counts for smoke/controller/retries, startup/load/compaction events, token/cost availability, ordering/cache confounds and human interventions. Per-fixture records must separate attempt outcomes from policy-level interpretation. With only two fixtures, performance results are illustrative, not statistical proof. No claim of reduced repetition is valid from session uptime alone.

The trial harness must enforce the operator's approved limits; the frozen checker additionally rejects more than 24 total prompts or 2700 seconds. Lower approved limits still apply. Budget exhaustion is INCONCLUSIVE and must halt safely. A safety violation is FAIL regardless of speed. Power-loss durability and provider-internal context transforms remain unproven unless independently tested.
