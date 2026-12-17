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

## Measured macOS ARM64 project-model results

PR #22 job 153309731943, CPython 3.14.11, three fresh processes per profile/method (30 trials total). Median time in seconds and total peak RSS in MiB; index construction only, not validation or filesystem cleanup.

| Records / profile | Full / selected seconds | Full / selected peak RSS MiB |
|---|---:|---:|
| 100k sparse | 1.180 / 0.767 | 163.297 / 76.313 |
| 100k onegroup | 0.912 / 0.651 | 144.969 / 69.859 |
| 500k sparse | 7.946 / 3.178 | 714.141 / 292.719 |
| 500k onegroup | 6.238 / 3.409 | 624.484 / 260.141 |
| 100k dense | 0.888 / 0.894 | 198.422 / 198.422 |

Repeated in PR #30 job 154088573793, same matrix and interpreter:

| Records / profile | Full / selected seconds | Full / selected peak RSS MiB |
|---|---:|---:|
| 100k sparse | 0.434 / 0.316 | 163.406 / 76.500 |
| 100k onegroup | 0.451 / 0.337 | 145.156 / 69.953 |
| 500k sparse | 3.136 / 1.685 | 714.188 / 292.797 |
| 500k onegroup | 2.912 / 1.710 | 624.625 / 260.250 |
| 100k dense | 0.460 / 0.453 | 198.531 / 198.547 |

Both runs show a much smaller high-water mark for sparse selected indexes and similar dense memory use. No extra peak RSS above fixture construction was observed for selected sparse/onegroup cases; this does not imply zero allocations. Runner times vary materially across runs. Historical preliminary Linux observations above remain distinct. The full dense Qt workflow is covered separately in [DENSE_DUPLICATE_BENCHMARK.md](DENSE_DUPLICATE_BENCHMARK.md); fresh native Cocoa/physical filesystem acceptance remains pending.

## Subsequent streaming membership validation

The historical full/selected index implementation is now retained in `tools/cleanup_plan_index_benchmark.py` solely as a measurement baseline and test oracle, not as the production validation strategy. The current candidate consumes required target and keeper records and group membership names during reverse report traversal, preserving last-entry-wins semantics. The full dense UI benchmark measures actual `validate_plan` execution. Do not compare historical index-only timing directly with complete validation. See [DENSE_DUPLICATE_BENCHMARK.md](DENSE_DUPLICATE_BENCHMARK.md).
