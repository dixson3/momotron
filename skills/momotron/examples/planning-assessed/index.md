# Planning with a pre-draft assessment (example)

Copy this directory to `.momotron/processes/planning-assessed/` and set
`"planning_process": "planning-assessed"` in `.momotron/config.json` (or pass
`momotron plan start <plan> --workflow planning-assessed`).

| Member | Description |
| :-- | :-- |
| [`process.yaml`](process.yaml) | Wrapper process (distinct id, reuses built-in components). |
| [`agents/assessor.md`](agents/assessor.md) | Assessment prompt. |
