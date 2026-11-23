# Readability baseline

Renderer baseline: `a966e71f1efd7fea64f56ba44a07d369e39d4aaa`, extracted to a temporary directory so active worker changes cannot affect the comparison.

Fixture: the existing `blog-voice/Momotron/consolidate-prosevoice` bundle cited by issue 1. Rendering wrote only a temporary HTML output, not the source bundle.

Chrome viewport: 1440 × 1000. Observed native SVG dimensions:

| View | Width | Height |
| :-- | --: | --: |
| Product dependency overview | 936 | 110.8 |
| Initial planning workflow | 4940 | 124 |
| Revision workflow | 1940 | 124 |
| Review | 1940 | 354 |
| Product execution | 1355 | 124 |

This independently reproduces the issue's reported planning and revision widths. Final comparison should retain readable text and process-instance boundaries, not simply shrink or rotate the flattened strip.

Local inspection artifacts: `/tmp/momotron-readability-before.html`, `/tmp/momotron-readability-before-metrics.json`, `/tmp/momotron-readability-before.png`. These temporary artifacts are conveniences; the table above records the observed baseline.
