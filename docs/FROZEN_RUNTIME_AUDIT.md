# Frozen runtime version acceptance

Baseline: `0e62e3392ef8609238669236b5b172b98e892c79`. Part of #12 and #18.

PR #25 mounted-image verification passed on macOS ARM64: 166 file/symlink records, 66 Mach-O files, 10 top-level declared libraries. Both CI runs passed 395 tests, one native Cocoa module skipped. Build runner generated a candidate CycloneDX 1.6 inventory. QtNetwork had no direct Brotli dylib load command; static or dynamic Brotli presence remains unresolved.

## New runtime verification

The exact `--runtime-info` argument is handled before normal application initialization. The mode reports only fixed runtime/version facts via JSON and exits, without starting QApplication, scanning user files, or opening the recovery journal. Other invocations follow the existing launch path. The probe uses CPython platform.python_version, ssl.OPENSSL_VERSION, Qt qVersion, PySide6 and Shiboken6 package version constants, and Python 3.14 compression.zstd.zstd_version_info (runtime library version: https://docs.python.org/3.14/library/compression.zstd.html).

During the mounted DMG audit, run the actual bundled executable with a minimal environment, temporary HOME/TMPDIR and working directory, timeout and exact expected runtime checks. Reject unexpected versions, architecture or non-frozen execution. No new third-party dependencies. Six tests cover the validator and early launch routing. The build remains local to the runner.

This confirms versions reported by the running frozen process, not all static components or precise corresponding-source provenance. PySide/Shiboken package constants are not independent native binary provenance proofs. The isolated temporary directory check is not an OS-level sandbox or a network-traffic test. Static inventory, source attribution and native manual acceptance remain necessary. No dependency or distribution-policy change. Native runtime check and new tests pending CI.
