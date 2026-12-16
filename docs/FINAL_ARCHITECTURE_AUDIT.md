# Final release audit — architecture and report preparation

Baseline: `54f032e84141ce3d3c36470f641a45662ef27102`. Part of #12.

## Architecture review

Inspected the direct and indented import statements of all 10 non-initializer core modules, three model modules and six service modules. No imports from Qt, Tkinter or either GUI package were found in those layers. The core and model modules do not import the service layer. The inspected dependency direction is consistent with the separation of models, filesystem logic, application services and UI. Private platform/safety helper imports exist between closely coupled modules; do not rename or split them without a specific benefit and regressions.

Reviewed presentation, tree model, result widget and duplicate selection code. The current model already shares prepared exact duplicate groups with ZIP results, debounces search, and updates details on keeper/selection changes. No duplicate mechanism is necessary. A full whole-project unused-symbol and dynamic Qt callback audit remains open; no symbol removed on incomplete evidence.

## Confirmed cancellation gap

Explicit-folder reports do not truncate duplicate rows at the automatic-scan limit. Previously, building the member rows and the concatenated searchable details for a single large exact or ZIP-content group did not check cancellation within those loops. Added cancellation checks per row and per detail, and after the search string is completed. Avoided an intermediate tuple containing the summary and all children. The final string join and casefold are still indivisible operations; there is no hard real-time cancellation bound.

The change does not alter group order, search text, report formats, scan scope, cleanup rules or filesystem writes. Four synthetic regression tests cover both member-row loops, cancellation inside detail generation and the original search format.

## Reproducible macOS benchmark

Added a path-scoped workflow and manual dispatch for the existing cleanup-plan index benchmark. It runs each original/full and selected index strategy three times in a fresh process on macOS ARM64, using the locked Python. Profiles: 100k records sparse/onegroup/dense, and 500k sparse/onegroup. Prints raw samples and medians to the workflow log. No external dependencies, application binaries, or uploaded artifacts. Dense profile at 500k is omitted to bound runner resource use.

The benchmark measures the actual project index-construction code, not UI rendering, selection construction, filesystem safety checks or native Cocoa. Timing is observational rather than a pass/fail performance threshold. The test matrix and results need to be verified in CI. Native dense-group selection, confirmation and report presentation performance remain open.

## Release status

No public DMG, no dependency change. Native acceptance, full compliance and Qt security disposition remain blocked/pending.
