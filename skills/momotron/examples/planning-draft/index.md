# Planning draft replacement (example)

Copy this directory to `.momotron/processes/planning-draft/`. Every planning workflow that
composes `planning-draft` (the default `planning`, `planning-with-research`) then uses it,
without editing the installed skill. Already-started planning runs keep their frozen copy.

| Member | Description |
| :-- | :-- |
| [`process.yaml`](process.yaml) | Replacement process (same id as the built-in component). |
| [`agents/designer.md`](agents/designer.md) | Design-note prompt. |
| [`agents/drafter.md`](agents/drafter.md) | Drafter prompt (copied from the built-in component). |
