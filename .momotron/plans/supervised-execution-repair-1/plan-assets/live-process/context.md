---
type: Context
okf_spec: MOMOTRON-PROCESS
description: Explicit gate branches prevent rejected live authorization from dispatching work.
---
# Live evaluation

This process uses outcome-bearing edges for both human gates. A reject at authorize-live goes directly to end; evaluator and rollout are skipped. Approve reaches the evaluator, whose contract requires durable budget authorization and safe child-gate mediation. Model calls are not made during plan review. The full requirements and evidence checker live in the enclosing plan's plan-assets directory and are pinned by its definition digest.
