---
type: Metric
title: "Original title"
description: "The original claim."
status: stable # trust belongs to the old wording
x-human:
  notes:
    preserve: 'literal # content'  # untouched
sources:
  - id: public
    title: "Change"
    resource: "https://example.org/change"
generated:
  by: "agent/previous"
  at: "2021-01-01T00:00:00Z"
verified:
  - by: "human:reviewer"
    at: "2022-01-01T00:00:00Z"
    x-note: historical
---
# Original title

Human notes before the definition.

## Definition

The original claim.[^public]

## Example

A human example with deliberate spaces.  

[^public]: Change
