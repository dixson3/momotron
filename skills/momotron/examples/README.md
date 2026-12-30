# Momotron examples

The [graph plan template](graph-plan/plan.edn) is the EDN definition copied by `momotron graph new <plan>` to the configured collection. `graph new --template FILE` selects a different EDN definition.

For a scratch project with generated directory identifiers, write `.momotron/config.json` as follows.

```json
{
  "plans_root": "docs/plans",
  "plan_name_template": "mplan-{seq}-{hash}-{name}",
  "plan_sequence_width": 3
}
```

Each placeholder occurs once. The sequence has at least three digits, and the suffix uses five characters from `a-z` and `0-9`. Requested and generated aliases start with an ASCII letter, use only ASCII letters, digits, underscores, dots, and hyphens, and fit within 63 characters.

Run `momotron init` and `momotron graph new demo`. Edit the reported `plan_file`, for example `docs/plans/mplan-001-k8s2q-demo/plan.edn`. Pass the returned `plan` to `momotron graph validate` and `momotron plan start <plan> --actor <you>`. You can also pass the returned absolute `path` with the original `--project` after changing the collection. Start can return exit 10 with an active packet. Submit that exact attempt before requesting the next role. Follow [planning and review](../SKILL.md#plan-and-review) until validation. Use the `run_dir` from `momotron graph resume` to locate and verify a published record. Keep the run and allocation state local. The [runtime guide](https://github.com/dixson3/momotron/blob/d055d88622f1de897dc60b04f37201b2ed871278/docs/graph-runtime.md#generated-plan-identifiers) shows the naming rules and a complete CLI example.
