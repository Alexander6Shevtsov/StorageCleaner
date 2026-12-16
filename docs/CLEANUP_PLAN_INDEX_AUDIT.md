# Cleanup plan index audit

Base: `a292fb3257a4595357ac1406fdd47e1e6f24505f`. Part of #12. The previous validator built a path index for every file and a membership set for every duplicate group before checking even a single selected operation.

## Change

For selections smaller than one quarter of inventory count, retain only the paths, group keys and membership names needed by the plan. Traverse the full inventory, including later path aliases, preserving the original last-entry-wins semantics. Keep the existing full indexes for larger selections. All subsequent keeper, inode, scope, metadata, membership and root checks are unchanged. No change to filesystem actions, hashing, journal or restoration.

The threshold is a conservative implementation choice, not a measured optimum. Time complexity still includes a full inventory traversal. Dense selections retain the prior index strategy.

## Preliminary model measurements

A standalone simplified Python model of index construction and membership checks was measured in Linux with Python 3.13.5. These single-run observations are not measurements of the actual application, CPython 3.14.11 or macOS; they justify testing the approach, not a final speed claim.

| Records | Profile | Full / limited time (s) | Additional peak RSS, full / limited (MiB) |
|---:|---|---:|---:|
| 100,000 | One selected pair among many groups | 1.923 / 1.281 | 75.9 / 5.5 |
| 100,000 | One selected pair in one large group | 1.356 / 1.082 | 63.4 / 5.5 |
| 100,000 | Dense selection (full-index fallback) | 3.532 / 3.922 | 100.1 / 101.8 |
| 500,000 | One selected pair among many groups | 9.857 / 4.681 | 364.4 / 5.5 |

## Reproduce with project models

Run each variant in a fresh process, at least three times, on the same host. For example, from the project root:

```bash
python -B -m tools.cleanup_plan_index_benchmark --count 100000 --profile sparse --method full
python -B -m tools.cleanup_plan_index_benchmark --count 100000 --profile sparse --method selected
```

Repeat for onegroup and dense, then 500,000 and 1,000,000 records where memory allows. The tool measures index construction only, checks selected membership and records, and reports total and additional peak RSS. No files are created or moved. Full end-to-end Cocoa stress testing of dense duplicate groups, cleanup selection construction, confirmation and journal remains open. Native timings are NOT TESTED at this revision.
