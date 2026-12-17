# Dense duplicate benchmark

Baseline: `7e2b215eef6f093c7d9cd03c7d7a9627a0a49547`. Part of #12.

Prior #20/#22 measured cleanup validation index construction for sparse selections. The remaining question is the cost of the full duplicate UI workflow when many entries are eligible for cleanup.

The existing macOS ARM64 build workflow runs 15 fresh-process trials with the actual Qt interface and project models, using 10k and 50k synthetic records in one group or in pairs and 100k records in one group. The 100k pairs case is deliberately deferred to keep runner cost bounded. All records have unique synthetic inode identities, equal compatible metadata, no real filesystem data. No scanner, journal, Trash or cleanup service is invoked. The confirmation dialog is actually constructed, but its modal exec is replaced by a rejection. The synthetic paths are not accessed.

Measured stages include fixture creation, report preparation, attaching the snapshot to DuplicatesPage, filtering, selecting all including hidden groups, building and validating the plan, constructing/rejecting confirmation, clearing selection, expanding/collapsing the first group, switching cleanup mode, selecting again, invalidating, closing and garbage collection. Each stage reports synchronous elapsed milliseconds and a separate processEvents duration. The latter is not a continuous heartbeat or proof of native UI responsiveness. Peak RSS is the process high-water mark, not current allocation or a leak measurement.

Checks enforce the number of records and selected targets, logical byte count, independent target/keeper identities, one keeper per group, correct filter/mode behavior, no emitted cleanup request, and invalidation. Callback exceptions fail the run.

Use three-run medians as observations, not flaky CI timing thresholds. No product implementation or safety behavior is changed until real results identify a bottleneck. Native Cocoa GUI behavior, heterogeneous metadata, actual journal/cleanup IO, long-term memory retention and very large dense pair reports remain separate acceptance work. Results pending workflow completion.

Both the standalone workflow and the separate job in the existing index benchmark workflow failed to schedule any jobs, with no accessible diagnostics. Restore the index benchmark workflow unchanged. Run the dense benchmark as a conditional step after the existing ARM64 build and mounted-image audit, reusing the hash-locked packaging environment. For PR merge commits, compare the first parent with HEAD and skip when none of the relevant benchmark inputs changed. Manual dispatch runs the full matrix. No benchmark thresholds or product changes. Runner timeout increased to 40 minutes to accommodate the experiment.

## Baseline measurements, PR #27

ARM64 job 153627412442, commit `d6f969c`, 15 trials passed all selection and plan invariants. Median synchronous seconds (three fresh processes per profile); peak RSS in MiB.

| Records / profile | Prepare | Snapshot | Restore filter | Mode | Select all (content) | Validate | Peak RSS |
|---|---:|---:|---:|---:|---:|---:|---:|
| 10k one group | 0.064 | 2.011 | 2.066 | 1.716 | 1.900 | 0.408 | 149.391 |
| 10k pairs | 0.092 | 0.802 | 0.556 | 1.337 | 1.404 | 0.253 | 141.344 |
| 50k one group | 0.322 | 12.261 | 11.798 | 8.351 | 8.965 | 1.758 | 376.281 |
| 50k pairs | 0.455 | 3.721 | 2.595 | 7.143 | 6.949 | 1.016 | 338.422 |
| 100k one group | 0.626 | 21.317 | 20.466 | 15.462 | 15.801 | 3.228 | 608.359 |

100k expand 4.419 s, plan construction 0.747 s, rejected confirmation 2.196 s. These are offscreen observations, not native responsiveness proof.

## First UI optimization

Cache case-folded or numeric sort keys for one column per source model, by sibling group; reset on structural changes, invalidate reason keys on keeper/mode changes. Access immutable group search text directly. For the cleanup view only, disable automatic dynamic sorting of immutable columns on selection notifications; explicitly re-sort mutable reason column after keeper/mode/invalidation changes. Bulk checkbox changes publish only CheckStateRole, preserving selection details, counts and model notifications. Keep selection eligibility, exact plan validation, all cleanup safety rules and source report unchanged. Add regression tests for cached sort/filter/reset and keeper/checkbox reason sorting. Full 15-run comparison and CI pending. No timing target is treated as achieved until measured.

### First optimization measurements (not accepted for merge)

Head `59b6c60`, ARM64 build job 153658945021: all 15 synthetic trials completed. Median synchronous seconds, peak RSS MiB:

| Records / profile | Snapshot | Restore filter | Mode | Select all (content) | Validate | Peak RSS |
|---|---:|---:|---:|---:|---:|---:|
| 10k one group | 0.570 | 0.415 | 0.161 | 0.216 | 0.381 | 150.297 |
| 10k pairs | 0.478 | 0.309 | 0.557 | 0.416 | 0.227 | 142.734 |
| 50k one group | 4.100 | 2.723 | 1.121 | 1.571 | 2.116 | 379.297 |
| 50k pairs | 3.269 | 2.249 | 4.303 | 2.942 | 1.373 | 347.281 |
| 100k one group | 7.140 | 4.659 | 2.072 | 2.725 | 3.897 | 665.750 |

100k expand 5.943 s. 50k pairs invalidation regressed from 0.023 s to 2.809 s. The faster timings are preliminary: push CI job 153658700845 failed test_cached_sort_keys_refresh_after_group_reset_and_filter after restoring the filter (Zulu appeared before alpha). Disabling dynamic sorting left newly visible rows unsorted. Restore the explicit active sort after query/criterion changes when dynamic sorting is disabled. Preserve the failing regression test; rerun the full matrix. Do not treat the measured speedup as accepted until correctness passes. Native GUI responsiveness remains unverified.

### Corrected sort measurements and invalidation regression

Head `fd6e28c`, ARM64 build job 154059371943, all 15 trials and both CI checks passed (403 passed, one native module skipped). Median synchronous seconds, peak RSS MiB:

| Records / profile | Snapshot | Restore filter | Mode | Select all (content) | Validate | Peak RSS |
|---|---:|---:|---:|---:|---:|---:|
| 10k one group | 0.776 | 0.952 | 0.201 | 0.276 | 0.517 | 150.250 |
| 10k pairs | 0.552 | 0.633 | 0.649 | 0.444 | 0.259 | 142.719 |
| 50k one group | 5.257 | 7.190 | 1.522 | 2.030 | 2.986 | 379.453 |
| 50k pairs | 4.144 | 3.958 | 4.881 | 3.772 | 1.766 | 347.328 |
| 100k one group | 7.164 | 10.370 | 2.012 | 2.553 | 3.772 | 615.375 |

100k expand 5.111 s. Crucially, invalidation of 50k paired records now takes 3.334 s compared with 0.023 s on the baseline. This is a material regression in disarming cleanup. Restore the original no-per-group-notification behavior when disabling cleanup for an unchanged report: clear selection and position index, invalidate mutable reason sort cache, notify reason sorting if necessary, retain the report and use the existing page viewport update. Rebuild positions if cleanup is subsequently enabled on the same groups. Add a regression test for disabled checkboxes, unchanged report, zero dataChanged signals during invalidation, disabled action buttons and correct re-enabled mass selection. Require fresh CI and benchmark before merge. No cleanup safety or authorization change.

### Accepted first optimization (PR #28)

Head `3f14e6f`, merged as `592b691`; ARM64 job 154064111210, all 15 trials and both CI checks passed (404 passed, one native module skipped). Median synchronous seconds, peak RSS MiB:

| Records / profile | Snapshot | Restore filter | Mode | Select all (content) | Validate | Peak RSS |
|---|---:|---:|---:|---:|---:|---:|
| 10k one group | 0.557 | 0.788 | 0.150 | 0.208 | 0.306 | 148.641 |
| 10k pairs | 0.803 | 0.662 | 0.669 | 0.567 | 0.325 | 140.750 |
| 50k one group | 4.433 | 5.783 | 1.159 | 1.747 | 2.289 | 377.594 |
| 50k pairs | 2.884 | 3.027 | 4.302 | 2.788 | 1.164 | 345.344 |
| 100k one group | 6.534 | 9.918 | 2.426 | 2.474 | 3.368 | 663.828 |

50k pairs invalidation: 3.334 s before correction, 0.03362 s after (baseline 0.02260 s). 100k expansion remains 5.185 s; peak RSS and expansion regress versus the original baseline. Different runner loads limit strict timing comparisons. Increment accepted, performance goals not achieved.

## Separate callback profiling before tree redesign

Two additional 10k diagnostic runs (one large group and pairs), in the same locked ARM64 environment, instrument eight synchronous operations with cProfile. Emit per-stage top 20 entries by cumulative and exclusive time, plus the 20 most frequently called project functions, with call counts. Paths outside the project are reduced to basenames. Diagnostics are excluded from the unchanged 15-sample timing matrix; aggregation rejects instrumented samples. Profiling overhead and nested cumulative times mean these are attribution aids, not wall-clock comparisons or a complete breakdown of Qt/C++ work. No new dependency or application implementation changes. This is intended to identify the lowest-risk approach to lazy child materialization, sorting/filtering and selection costs before altering index/selection semantics. Results pending.

### Callback profiling results (PR #29)

Head `8b70aaf`, merged `49ee0fc`, ARM64 job 154078458510: 15 uninstrumented trials and 16 stage profiles. 10k-onegroup snapshot: 99,587 index/hasIndex calls; filter restore: 198,911 index/hasIndex calls, 99,424 lessThan calls; expansion: 20,000 can_select and 79,998 path calls; bulk selection: 59,997 path calls; validation: 89,992 path calls. 10k-pairs content select: refresh_groups 0.432 s cumulative, select_extras 0.585 s cumulative with instrumentation. Cumulative costs overlap and are not additive. Uninstrumented 100k-onegroup medians: snapshot 8.707 s, filter restore 10.406 s, expand 4.915 s, mode 1.977 s, content select 2.427 s, validate 3.589 s, peak RSS 615.797 MiB. No native GUI acceptance.

## Second optimization: remove repeated work without changing tree shape

Replace QAbstractItemModel.hasIndex's virtual row/column round trips with identical explicit bounds and parent checks in ResultTreeModel.index. Reuse operation-local Path objects for selection, alias marking, blockers and plan validation; reuse existing selected-path keys for deterministic plan ordering. Keep exact Path equality, eligibility, inode deduplication, keeper selection, compatible(), membership and root validation unchanged; no global or per-record path cache. Existing Qt model tester plus explicit invalid parent/row/column tests, and a selection/keeper/plan round-trip test in both modes. Keep 15 timing samples and 16 diagnostic profiles to measure changes. No lazy row count or index identity change in this increment. Further tree redesign depends on measured remaining overhead. Results pending.

### Second optimization results (PR #30)

Head `6005cbb`, merged `fe0c007`, ARM64 job 154088573728: all 15 trials and 16 stage profiles passed. 10k-onegroup bulk Path calls 59,997 -> 20,000, expansion 79,998 -> 40,000, validation 89,992 -> 59,995; filter restoration rowCount calls 198,915 -> 4. 100k-onegroup medians: snapshot 6.170 s, filter restore 8.857 s, expand 3.544 s, mode 2.251 s, content select 1.368 s, create plan 0.300 s, validate 4.342 s, peak RSS 618.703 MiB. Validation wall time remains variable and regressed against the original baseline. Both CI checks passed (405 passed, one native module skipped); cleanup index benchmark also passed 30 trials.

## Defer large duplicate groups until first expansion

For the cleanup tree only, groups with more than 1,024 children initially expose their summary and a fetchable child branch. The threshold is an engineering choice, not a measured optimum. Full immutable RowGroup children, report, search text, eligibility and selection remain available from the beginning. On first expansion, Qt fetchMore inserts all child rows in one model notification; normal proxy sorting applies to the complete set. Loaded rows remain accessible on collapse, filtering and re-expansion until the report resets. No pagination or removal of records; expansion may still be expensive and peak RSS may not fall after all rows are loaded. This deliberately isolates the cost of initial proxy mapping and sorting from first expansion, without changing source row identities after loading. Child insertion no longer refreshes the root-group counter. Test hidden/unloaded selection, search of an unloaded last file, descending sort, checkbox and keeper behavior, invalidation and reset. Benchmark checks deferred state before snapshot/filter restoration and all rows after actual tree expansion. Preserve the same 15 uninstrumented trials and two diagnostic runs. No change to cleanup safety checks. Results pending.

Initial push CI job 154106170875: new lazy-group regression passed, but the older rejected-group search test expected all 2,000 children to be eagerly exposed immediately after a successful filter. Its original assertion that a rejected group is evaluated exactly once remains unchanged; now additionally assert the accepted branch is fetchable with no premature children, explicitly fetch it and require all 2,000 children. This changes only the test's eager-loading assumption, not the original filtering invariant. Full CI rerun required.

### All-at-once deferred loading results (not accepted for merge)

Head `51fa94c`, ARM64 job 154107312371, 406 passed and one native module skipped in both CI checks. 15 uninstrumented trials, 16 diagnostic profiles. 100k-onegroup median snapshot 1.828 s, filter restore 0.00139 s, first expansion 12.630 s, mode 2.592 s, mass select content 1.264 s, validation 4.112 s, peak RSS 665.906 MiB. 10k-onegroup initial index calls 99,587 -> 163 and filter restore 198,911 -> 63, but expansion 179,499 index and 80,000 Path calls. First expansion became materially worse and peak RSS increased. Do not merge this intermediate approach.

### Bounded sorted batches

Expose at most 1,024 children on each fetch, using a compact ordered array of all child positions computed once for the current sort column/direction before the first fetch. The loaded prefix is globally sorted, not merely sorted within each batch. Source indices remain stable as more rows are appended; immutable report/search/cleanup eligibility and mass selection remain full-sized. For a changed sort specification or mutable reason ordering, materialize any partially loaded group before normal Qt sorting rather than silently losing selected rows or presenting an incorrectly ordered prefix. This is a conservative fallback and may still pause for a large group on a sort change. No permanent loss or truncation of records. Tests cover two batches, full search/selection, ordering, persistent index across sort changes, mutable keeper reasons and reset. The benchmark now distinguishes first expansion, second batch and bulk materialization of remaining children while collapsed; later stages still use the full report/tree. First expansion no longer measures an identical full-child workload; compare both first visible batch and complete materialization, not first-batch time alone. Peak RSS remains measured across complete materialization and cleanup selection. Native scroll/keyboard/accessibility acceptance remains open. Results pending.

Initial bounded-batch push and PR CI passed, but ARM64 job 154113280734 failed the benchmark assertion that first tree expansion must load exactly one batch. QTreeView can call fetchMore more than once during an expansion/layout; one model fetch remains bounded at 1,024 children. Allow a bounded first prefix of at most three batches, record the actual counts, and require the next user-triggered batch to append exactly the expected rows. Qt's scrollbar-triggered fetch also depends on the final expanded visible branch; add an explicit keyboard-accessible “Показать ещё” control for the selected group/child so a large group before other groups is not stranded. It expands or fetches without modifying cleanup selection, hides when all children are loaded, and displays the remaining count in its tooltip. Add an actual visible Qt test with a large nonfinal group, load all batches via the button, and verify selection is preserved. Benchmark uses the real button for the next batch; native Cocoa/VoiceOver acceptance is still separate. References: https://doc.qt.io/qt-6/model-view-programming.html and https://codebrowser.dev/qt6/qtbase/src/widgets/itemviews/qtreeview.cpp.html (framework behavior reference, actual target Qt 6.12.1 validated in CI).

Head `2693fab`: both CI checks passed (409 passed, one native module skipped), including actual visible load-more button test and stable source identity/keeper tests. ARM64 job 154116066165 verified the mounted candidate and runtime but stopped in the first dense trial: initial expansion exposed 3,072 rows, and after the next button action plus event processing 5,120 rows were exposed. The benchmark incorrectly treated the whole UI action as one fetch call. Observe actual source rowsInserted ranges, require every insertion to be contiguous and at most 1,024 rows, and check total growth separately for expansion, selecting the group, and clicking load more. Keep a maximum of three batches per observed UI action as a conservative runaway-fetch guard and require at least the requested batch on the button action. Log actual row and batch counts; preserve globally sorted prefix, complete materialization and cleanup invariants. No production code change in this correction. No performance claim until the entire matrix passes.

### Bounded batch results (merged PR #31)

Head `886cbd7`, main `c1911d7`, ARM64 job 154159393918: 15 timing trials, 16 profiles; both CI jobs and post-merge manual run 50046558336 passed (409 passed, one native module skipped). Every large-group trial observed three 1,024-row insertions at expansion and two more on load-more, none on selection. 100k-onegroup median: snapshot 1.574 s, collapsed filter restore 1.22 ms, first expansion 280.3 ms, next action 17.52 ms, full remaining materialization 3.797 s, mode 2.053 s, content select 1.329 s, validate 3.553 s, peak RSS 666.328 MiB. Full expansion is not comparable to first visible batch. Peak stage RSS is a high-water mark, not current allocation: fixture 120.23 MiB, report preparation 270.59 MiB, initial selection model 385.78 MiB, initial mass selection 456.38 MiB, plan creation 467.14 MiB, validation 608.53 MiB, confirmation 609.42 MiB, content selection 666.33 MiB (representative 100k run). High-water after partial/full materialization does not by itself identify retained allocations. No native acceptance.

## Reduce duplicated selection variant objects

Share each equal immutable VariantKey within its group rather than retaining a new equal tuple for every path. Preserve member-order path assignment, exact metadata equality, eligibility, keeper and alias checks. In content mode reuse original immutable metadata if removal of last-used attributes leaves it unchanged; otherwise create a replacement as before. Sort selected path keys directly for plan generation, avoiding a temporary tuple for every dictionary entry. No changes to validate_plan or filesystem safety. Regression covers strict/content equality, metadata immutability, last-used attributes vs unrelated attributes, canonical key reuse, selected counts and plan validation. Measure with the existing full matrix; expected memory improvement is a hypothesis, not a result. Peak RSS and wall-clock measurements pending.

### Compact variant results (merged PR #33)

Head `405707e`, main `ed15610`, ARM64 job 154285009706. 410 PASS / 1 skipped in both CI checks, 30 index trials, 15 dense timing trials and 16 profiles passed. 100k-onegroup median peak RSS 666.328 -> 634.672 MiB; snapshot high-water 385.781 -> 374.094, plan 467.141 -> 449.297, validation 608.531 -> 596.813 MiB. Plan creation 317.31 -> 113.43 ms; validation 3.553 -> 4.241 s, snapshot 1.574 -> 1.820 s, first expansion 280 -> 355 ms. Timing varies; no blanket speedup. Candidate runtime and mounted inventory verified; no binary uploaded.

## Verify selected membership without retaining a second inventory index

Build target path-to-record requirements once, separately collect keeper requirements and group member names. Preserve all existing scope, timestamp, mode, path/inode uniqueness, compatibility, roots and one-keeper-per-variant checks. Then traverse the immutable inventory and exact groups in reverse; consume each required path/group at its first (last original) occurrence. Reject mismatched records, missing paths, conflicting expected keeper records and missing group names. No filesystem access, and no display-name substitution for Path equality. The former index builder remains in the historical benchmark tool, and the previous validator is retained as a test oracle for deterministic differential tests (320 cases plus explicit conflicting keeper records). Measure actual validation in the existing dense UI matrix. No promised memory or timing gain before measurements. Results pending.

### PR #34 benchmark scheduling correction

The standalone index benchmark run 50050640717 was cancelled three times before a runner was assigned (runner ID 0, no steps). The PR's primary CI and ARM64 build completed successfully, including the dense UI matrix; this does not establish a successful historical index benchmark. Keep the historical 30-sample matrix, Python version, ARM64 runner, invariant checks and median reporting unchanged. Extract its existing commands into a shared shell script. Run it as a path-conditional step of the existing ARM64 build for affected pull requests and on manual builds, preserving manual standalone dispatch for historical comparisons. This is a scheduling change, not a bypass of the measurement gate. No production code, dependencies, security checks, publishing policy or binary upload changes in this correction. Require fresh CI and all applicable ARM64 benchmark steps to pass before merge.

### Reverse membership validation results (merged PR #34)

Head `14d0440`, main `900c790`, ARM64 job [154537918454](https://github.com/Alexander6Shevtsov/StorageCleaner/actions/runs/50061299714/job/154537918454), second attempt. Both CI checks passed (412 PASS, one native module skipped); 15 uninstrumented dense trials, two separate diagnostic processes and all 30 historical index trials completed. Mounted-image audit and frozen runtime checks passed; no binary uploaded.

Median synchronous times in seconds (three fresh processes per profile); RSS in MiB:

| Records / profile | Snapshot | Restore filter | Mode | Select all (content) | Validate | Peak RSS |
|---|---:|---:|---:|---:|---:|---:|
| 10k one group | 0.107 | 0.00067 | 0.136 | 0.072 | 0.192 | 153.703 |
| 10k pairs | 0.353 | 0.322 | 0.350 | 0.223 | 0.130 | 141.391 |
| 50k one group | 0.576 | 0.00080 | 0.648 | 0.535 | 1.058 | 365.781 |
| 50k pairs | 2.035 | 2.054 | 2.987 | 1.823 | 0.891 | 336.156 |
| 100k one group | 1.242 | 0.00091 | 1.065 | 0.943 | 2.128 | 630.531 |

100k-onegroup first expansion 199.4 ms (3,072 exposed rows), remaining materialization 2.635 s, plan construction 82.0 ms, validation-stage high-water RSS 528.344 MiB. PR #33 recorded 4.241 s validation and 596.813 MiB validation-stage high-water RSS. Peak RSS remains above the original #27 baseline of 608.359 MiB; first-batch expansion is not comparable to original full expansion. These are observational results across hosted runners, not proof of causal speedup, whole-Mac scan speed, retained allocation, native responsiveness or final performance acceptance. Historical full/selected index measurements do not measure the production reverse validator. Continue with fresh native acceptance before making stronger claims.
