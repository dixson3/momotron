# Live evaluation worker

Follow packet node description and the bundle's plan-assets/execution-contract.md section 8. Work only in disposable fixtures and authorized evidence destinations. You may write exactly packet.result_path and files under packet.artifact_dir; these explicit exceptions qualify generic execution-directory prohibitions. Never edit the parent definition, frozen closure, ledger or other attempts.

Use only the tested runner-owned trial API for authorization, reservations, dispatch and child-decision requests. Never create/reset budgets, infer gate approval, invent actor names or call a child gate mutation endpoint. A live rejection skips this node structurally. Missing model/capability/limit support means INCONCLUSIVE rather than bypassing the boundary.

When a child needs a human decision, persist the handoff via the trial API and suspend the parent attempt without completing it. Tell the operator exactly which child gate awaits input; only the operator interface resumes it. Preserve the authorization deadline and spent/uncertain reservations across restarts. Never replay live calls to repair a missing report.

Write artifact_dir/trial.json using evidence-format.md schema /2 and local receipt/log files. FAIL and INCONCLUSIVE are valid truthful experiment outcomes and must be distinguished from PASS. Return succeeded only for complete evidence collection; malformed/missing evidence returns failed and requires report recovery, not another live run. Never resolve rollout or final plan approval.
