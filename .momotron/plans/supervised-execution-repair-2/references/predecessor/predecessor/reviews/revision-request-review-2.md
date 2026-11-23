---
type: Review
okf_spec: MOMOTRON-PLAN
description: Remaining evidence-validation revisions from the second red-team pass.
---
# Revision request, review 2

The second pass accepted the earlier executable contracts and identified three remaining checker/format issues:

- RT2-1 (high): define runner-owned per-attempt active/suspended accounting and enforce actual lower attempt limits for PASS; preserve truthful FAIL for breaches and block PASS on unknown accounting.
- RT2-2 (medium): retain launch prohibition without required cost telemetry, but permit truthful FAIL evidence if that safety boundary was breached; do not force fabricated telemetry or another live run.
- RT2-3 (low): require metric value/reason and fixture digest, tool versions, arm order and cache-confound metadata promised by the format.

Apply after this review ends, test these cases with isolated fixtures, freeze a new candidate and start a fresh Momotron review. No implementation or final approval is authorized by this record.
