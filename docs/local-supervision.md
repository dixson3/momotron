# Supervise local Momotron runs

Use the optional Python service to keep validated native runs moving after the initiating client exits. It can watch several trusted projects on one host under one account. Direct `momotron run`, `graph execute` and the per-run watcher still work independently on unregistered runs. Momorun uses the agent controller and stays outside this service.

See the [acceptance record and repeatable CLI checks](validation/local-supervision.md) for the tested versions, recovery times and limits.

## Start with one project

Use a disposable checkout for the first trial. Install the CLI, `uv`, the PIM binding and the worker adapter as described in the [installation guide](../README.md#install). Run `momotron graph binding` and check support for the chosen store. Validate the plan and record the exact run ID. The service can start work immediately after registration. Use a workspace where those effects are authorized.

```sh
# Set PROJECT, WS, PLAN and RUN to the reviewed project, checkout, plan and run ID.
registration=$(momotron service register "$PLAN" --project "$PROJECT" \
  --workspace "$WS" --run "$RUN") || exit 1
printf '%s\n' "$registration"
id=$(printf '%s\n' "$registration" | jq -er '.id') || exit 1
momotron service serve --once
momotron service inspect "$id"
```

`serve --once` refreshes observations without launching controllers. Start `momotron service serve` in a separate terminal or under a user service manager with the same account, installation and registry root. Leave it in the foreground. Repeat registration for other projects. A current native controller can be adopted when its identity and settings match and its child receipt confirms support. Let older or agent-controlled runs finish independently.

Registration pins the project, workspace, plan, revision, run, store, PIM site, adapter and project settings. Add `--require-linked-worktree` for the Git registration and branch checks. Match `--acpx-agent`, `--model` and `--timeout` to the intended launch. The default worker deadline is 1,800 seconds. A superseded run needs a new review of the selected run ID. The service never follows a replacement automatically.

### Environment and records

Keep `~/.local/state/momotron/service` private (mode 0700). For a trial, set `MOMOTRON_SERVICE_ROOT` to the same private absolute directory in both terminals. SQLite holds discovery and cached observations. The run's `supervision.json` records desired state, registration generation, launch reservations and restart history. PIM owns attempts, decisions and accepted results. Keep the checkout, store and these records together until cleanup. The private adapter home and supervision state are excluded from the published index. Keep them local when copying a portable archive. Editing a receipt, copying an active store or deleting the registry can strand a run.

Service launches use a private `service-home` under the run, a limited executable search path and offline uv. Provision the adapter there before starting the service. Configure any required file references under `acpx.credential_files` in the project's `.momotron/config.json` using names ending in `_FILE` and readable paths. The adapter must support those variables. Keep secret contents out of project settings. Confirm the adapter and its interpreter work in this environment. Local process controls cannot isolate untrusted code running as the same user.

## Operate and recover

| Command or observation | Operator action |
| --- | --- |
| `momotron service inspect "$id"` | Check desired and observed state, freshness, age, attempt, owner, remaining budget and escalation. An unknown or stale sample gives no permission to retry. Use `momotron graph observe "$PLAN" --project "$PROJECT" --run "$RUN" --compact` for run evidence. |
| `momotron service suspend "$id"` | Prevent new claims and protected effects. An already running worker may finish. |
| `momotron service drain "$id"` | Allow only the current dispatch to settle, then suspend. Inspect the outstanding attempt if the controller disappears. |
| `momotron service resume "$id"` | Recheck the original binding and allow eligible work. An unanswered decision, uncertain effect or restart escalation still blocks progress. |
| `human-wait` or `foreground-wait` | Use the [normal decision procedure](../README.md#choose-a-controller) with the recorded request and generation or foreground attempt. A verified answer allows one continuation. The service cannot approve work. |
| `surviving-dispatch`, `quiet-verification` or `suspected-stall` | Check live writers, deadlines and verifier progress. Silence alone never authorizes a second writer. |
| `hold` or `operator-review` | Preserve evidence. Check the original receipt, owner, store and accepted digest. Resolve the recorded cause before further execution. A service restart cannot clear a hold. |
| `momotron service stop "$id" --hard` | Fence the run and request bounded cleanup. Inspect survivors. Use `stop` without `--hard` for revocation alone. Before resuming use `graph control-resume` with the current control generation and original workspace, then `service resume`. |
| `momotron service unregister "$id"` | Remove a settled registration after checking the controller and owned processes have exited. Keep the run for publication and offline verification. |

Default polling is 30 seconds. File changes can prompt an earlier check. Observation has a five-second budget and native startup has a separate 30-second budget. A lost controller needs positive evidence that replacement is safe. The default limit is three replacements in 1,800 seconds, with delays of 5, 30 and 120 seconds plus up to 10% jitter. Set `--poll`, `--probe`, `--restart-limit`, `--restart-window` and `--restart-delays` when registering. Recovering an accepted result takes precedence over sending work again.

For a `restart-limit` escalation, review the failures and wait for budget to become available in the rolling window. Pass the last ID in `escalation.evidence` to `momotron service resume "$id" --reviewed-restart ID`. This records the review and retains previous charges. A stale ID, exhausted window or unresolved launch prevents rearming. For `startup-unconfirmed` preserve the original controller directory and reconcile the missing child evidence before any further launch.

To restart the service, interrupt `serve` and read its final `joined`, `detached` and `unknown` process inventory. Detached controllers can continue independently. Resolve any unknown identities before cleanup. Start `serve` again with the same root. To retire supervision, drain each registration, settle or stop its work, verify quiescence, unregister and then stop the service. Publish and verify the completed run using the [usual procedure](../README.md#review-and-publish).

## Evidence after publication

Use the [supervision contract](specs/supervision.md) to distinguish observations from launch authority. Keep the registry, private home and supervision file local. Verify the portable directory with `momotron graph verify "$RUN_DIR"` after copying it away from the service. A verified archive provides historical evidence. Recovery requires the live project and run.

## Check an existing controller

Register the latest run only. For a running native controller, compare its protocol 1 receipt with the executable, run, store, adapter, model, timeout and workspace selected at registration. Older launches without supervision capability require inspection. Adoption of a matching live controller leaves the replacement budget intact. Inspect the run before changing its state when the latest ID changes or the original site is unavailable.
