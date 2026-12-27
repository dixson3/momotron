# Review a one-page OKF update

The checkout in `workspace/` contains a short definition and one public source. The source supports a different definition. A person verified the old wording. The new definition needs its own verification.

## Run the example

From the repository root, with the PIM binding available, prepare the optional tools once and run the example against a disposable checkout.

```sh
uv run --no-project -m tests.test_okf_env
MOMOTRON_PIM_REQUIRE=1 UV_OFFLINE=1 UV_PYTHON_DOWNLOADS=never \
  uv run pytest -q tests/test_okf_sync_e2e.py::test_cli
```

The test creates a private project and home, copies the checkout, starts `plan.edn`, and supplies deterministic planning replies. It runs each execution command in a fresh interpreter. It also publishes with drift refusal and verifies a store-free copy of the reported `run_dir`. Keep the run data local when adapting the example to your own plan collection.

## Follow the review

`controller-step` pauses at the comparison. Read the attempt ID from `foreground` and use `observe` to check that the same attempt is active. `okf-context` returns the selected evidence and the hashes for this run. `proposal.json` supplies the proposed wording. `Session.compare` fills in the scope, destination, comparison and source digests from that context and submits the complete answer with `worker-reply`.

Inspect the review text named by the intervention. The diff covers the definition, index and log. The checkout should still contain the original wording. `answer` records the human decision for that request and generation. After approval, `controller-step` performs the installation and records the receipt. `close` handles each owner returned by the controller. A rejected or stopped request leaves the bundle untouched.

The selection pins the source bytes and the plan pins the selection bytes. Preserve line endings when copying these files. To try a later revision, update both hashes and start a fresh run. The earlier approval covers only its original proposal and destination.
