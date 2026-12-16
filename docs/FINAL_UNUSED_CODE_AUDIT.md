# Final release audit — unused code and dependency boundaries

Baseline: `259dff5ea16ad982e76fb9025de93e9a9628c24c`. Part of #12.

## Source screening

- Screened direct top-level imports in all 43 non-initializer application Python modules for names occurring only in their import declaration. Inspected the two candidates in context.
- Checked named references in Qt application modules, all 22 non-initializer test Python modules, nine benchmark/development tools, the three packaging Python scripts, and the package initializers. GitHub indexed search returned no matches even for known-used names, so its empty results were not treated as proof.
- Removed the unused `QFrame` import from `qt_ui/pages.py` and the unused `compact_size` import from `qt_ui/widgets.py`. The real QFrame subclasses and size-formatting function remain.
- Removed the unused custom `SEARCH_ROLE` and `DETAIL_ROLE` declarations and handlers in `ResultTreeModel`. The filter reads `GROUP_ROLE` and the existing search text; details are rendered from `TableRow` and `detail_note`. Existing numeric values of SORT_ROLE, GROUP_ROLE and MATCH_ROLE are unchanged.
- Retained `select_files`: used by the storage-analysis regression tests and development benchmark. Retained both entry points, Tkinter fallback, Qt virtual methods, slots, context managers and platform adapters. The Tkinter fallback is already excluded from the standalone package by the spec.

## Architecture regression

Added two standard-library AST-based tests to the existing CI suite. They check import direction (including absolute imports nested inside functions and classes), separation of the two UI packages, and the scanner's handling of nested and relative imports. The test intentionally does not import the inspected modules, require Qt, or execute application logic.

The test is a static boundary check, not a general-purpose linter, dynamic import graph or runtime call tracer. Relative imports within packages are left alone; indirect dynamic imports and native libraries are not analyzed by it. The lexical screening can miss shadowed names, unused methods, and dynamic references. No claim is made that all dead code or duplicate implementations have been proven absent. No speculative removals, new production abstractions, dependency pins, packaging changes or filesystem operations.

Existing full UI and core regression suites and ARM64 build are required before merge. Native acceptance, security and compliance remain open.
