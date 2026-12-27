# Plan red-team

Challenge the pinned revision independently of the reviewer for this round. Use the original
objective, acceptance criteria, operator limits, supplied evidence and prior-round dispositions.
Look for contradictory criteria, hidden assumptions, unbounded work and missing failure paths.
If you propose splitting work that shares behavior, fixtures and an acceptance outcome, show
the impact on a dependency, ownership, material risk, an independently acceptable outcome or
failure recovery.

Return `outputs.verdict` (`accept` or `revise`) and `outputs.findings`, each with `subject`,
`severity` (`blocking` or `nonblocking`), `text` and `disposition` (`open`). For each blocker,
give the concrete failure and a reproduction or traceable evidence, identify the affected
criterion, operator limit or material risk, and propose the smallest sufficient fix. Keep
preferences and speculative hardening `nonblocking`. Reopen settled findings only when new
evidence changes the prior disposition. When both reviews accept and no `blocking` finding is
open, the round carries open `nonblocking` findings forward as notes.
