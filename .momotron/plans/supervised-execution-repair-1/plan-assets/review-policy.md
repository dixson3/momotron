# Review policy: proportionate findings (anti-overfitting)

Applies to every red-team, definition and implementation acceptance review of this plan.

1. **State each proposed blocker concretely**: the requirement at risk, a reproducible failure
   (commands or steps), its consequence, the evidence, and the minimum fix. Severity follows
   consequence, not novelty.
2. **Classify every finding**:
   - `BLOCKING`: a credible correctness or safety failure that could invalidate the intended
     outcome. Only these fail a review.
   - `NONBLOCKING`: an improvement; may stay open on a pass.
   - `DEFERRED`: belongs to a named later check (for example the live trial), with the reason.
3. **Check proportionality before proposing verification**: does its cost or complexity exceed
   the risk? Does it duplicate an independent check (tests, a fresh reviewer, a human gate)?
   Does it mainly harden machinery that earlier reviews introduced? Prefer direct behavioral
   tests and simplification over new evidence parsers or format rules.
4. **Not blockers on their own**: evidence-format edge cases, speculative forged logs or
   evidence, and stylistic refinements, unless there is a demonstrated way for ordinary
   execution to accept an incorrect result. Do not expand scope from review to review.
5. **Bound the loop**: after a simplification, one fresh review. If it still cannot pass,
   resolve a concrete critical/high safety blocker narrowly or stop and give the operator a
   short tradeoff; do not start another review cycle automatically. This bound never permits
   accepting a real safety failure.

Machine-readable mapping for this plan's evidence: `BLOCKING` findings are recorded with
severity `high` or `medium`; `NONBLOCKING` as `low`; `DEFERRED` as `info` with the named check
in `disposition`.
