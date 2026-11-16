# Independent real-fixture visual comparison

Rendered the same existing `blog-voice/Momotron/consolidate-prosevoice` bundle with the integrated renderer, writing only `/tmp/momotron-readability-after.html`. Chrome viewport: 1440 × 1000/1100.

| View | Old native width | New root native width |
| :-- | --: | --: |
| Initial planning | 4940 px | 306 px |
| Revision | 1940 px | 306 px |
| Review | 1940 px | 736 px |
| Product execution | 1355 px | 266 px |

The new planning root contains named collapsed subprocess shapes with separate expandable child views, rather than the old flattened strip. Across this fixture's nine BPMN views, intrinsic widths are 266, 306, 454, 266, 266, 266, 306, approximately 268, and 736 px. Text remains at its native readable size.

Primary-side browser checks:

- Opened Planning scope through its native subprocess control, then clicked its canonical scope-approval gate. Details showed the correct node, state, selection and operator evidence.
- Inspected screenshots of the planning root and expanded scope. Entry and completion labels identify their process; the scope view visibly shows approve and a dashed, display-only reject terminal with operator-action wording.
- Document width remained 1440 at desktop and 390 at mobile after expansion and selection.
- The exported page generated zero HTTP requests and zero page errors.

Local screenshots: `/tmp/momotron-readability-planning-after.png`, `/tmp/momotron-readability-scope-after.png`, `/tmp/momotron-readability-mobile-after.png`. Raw dimensions are in `/tmp/momotron-readability-after-metrics.json`. Full independent acceptance is still a separate Momotron node; these checks supplement it.
