# Dense duplicate benchmark

Baseline: `7e2b215eef6f093c7d9cd03c7d7a9627a0a49547`. Part of #12.

Prior #20/#22 measured cleanup validation index construction for sparse selections. The remaining question is the cost of the full duplicate UI workflow when many entries are eligible for cleanup.

The existing macOS ARM64 build workflow runs 15 fresh-process trials with the actual Qt interface and project models, using 10k and 50k synthetic records in one group or in pairs and 100k records in one group. The 100k pairs case is deliberately deferred to keep runner cost bounded. All records have unique synthetic inode identities, equal compatible metadata, no real filesystem data. No scanner, journal, Trash or cleanup service is invoked. The confirmation dialog is actually constructed, but its modal exec is replaced by a rejection. The synthetic paths are not accessed.

Measured stages include fixture creation, report preparation, attaching the snapshot to DuplicatesPage, filtering, selecting all including hidden groups, building and validating the plan, constructing/rejecting confirmation, clearing selection, expanding/collapsing the first group, switching cleanup mode, selecting again, invalidating, closing and garbage collection. Each stage reports synchronous elapsed milliseconds and a separate processEvents duration. The latter is not a continuous heartbeat or proof of native UI responsiveness. Peak RSS is the process high-water mark, not current allocation or a leak measurement.

Checks enforce the number of records and selected targets, logical byte count, independent target/keeper identities, one keeper per group, correct filter/mode behavior, no emitted cleanup request, and invalidation. Callback exceptions fail the run.

Use three-run medians as observations, not flaky CI timing thresholds. No product implementation or safety behavior is changed until real results identify a bottleneck. Native Cocoa GUI behavior, heterogeneous metadata, actual journal/cleanup IO, long-term memory retention and very large dense pair reports remain separate acceptance work. Results pending workflow completion.

Both the standalone workflow and the separate job in the existing index benchmark workflow failed to schedule any jobs, with no accessible diagnostics. Restore the index benchmark workflow unchanged. Run the dense benchmark as a conditional step after the existing ARM64 build and mounted-image audit, reusing the hash-locked packaging environment. For PR merge commits, compare the first parent with HEAD and skip when none of the relevant benchmark inputs changed. Manual dispatch runs the full matrix. No benchmark thresholds or product changes. Runner timeout increased to 40 minutes to accommodate the experiment.
