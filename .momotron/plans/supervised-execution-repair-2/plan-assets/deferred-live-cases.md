# Cases deferred to the human-authorized live trial

These are not validated by synthetic tests. They run only after `evaluation/authorize-live`
is approved by the operator, inside the existing budgets. Each is reported PASS, FAIL or
NOT_RUN/INCONCLUSIVE in the trial manifest (`trial.json` checks), never inferred.

| Case | Expected outcome | Why deferred |
| --- | --- | --- |
| L1 acpx cancel of a real running agent session started by this attempt | session cancelled, `signalled: true`, attempt interrupted, no other acpx session affected | needs a live agent/provider |
| L2 `adapter status` on a live session and after the agent exits | `process_alive` true, then false/`null` with a reason; never true for a foreign receipt | real ACP process lifecycle |
| L3 model selection on the live backend (`acpx.model`) | advertised model acknowledged before prompting; unadvertised model fails before any prompt | provider-specific capability lists |
| L4 planning smoke reaching the approval gate with a real worker | stops at approval; no product claim | live drafting obeys packet permissions |
| L5 session policies (fresh, persistent-group, bounded-group) on the two fixtures | metrics and rotation recorded per contract section 8 | performance, cache/context comparison |
| L6 interruption during a live publication or dispatch | blocks for human recovery; no automatic retry | real crash/disconnect timing |
