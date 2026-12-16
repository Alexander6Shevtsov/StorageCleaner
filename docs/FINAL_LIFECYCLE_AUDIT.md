# Final release audit — Qt lifecycle

Baseline: `1bcdf3c0eaecd26db24c1c20597f0e161d2a5b4d`. Part of #12. Static inspection, not a native macOS acceptance run.

## Finding and correction

`RecoveryPage.request_restore` and `choose_legacy` instantiate parent-owned QMessageBox objects without scheduling their destruction after `exec()`. Repeated confirmations/cancellations can retain hidden dialogs and their contents until the recovery page is destroyed. The same issue exists on the invalid legacy-path warning branch. Added deferred deletion in finally blocks, including the legacy file chooser, and kept all restoration request and confirmation semantics unchanged.

Two Qt regression tests exercise accepted/cancelled confirmations, invalid legacy paths and rejected file selection. They assert that parent-owned dialogs are removed after deferred-delete events, and verify that cancelled confirmations do not emit restoration requests. No real files are moved or restored.

## Other reviewed lifecycle paths

- ArchiveDialog uses WA_DeleteOnClose; the ZIP comparison, license, cleanup confirmation and history dialogs already schedule deferred deletion.
- StorageWorker serializes storage-analysis tasks, discards cancelled callbacks and waits for an active worker during shutdown.
- CleanerViewModel defers closing while a main task is active. Scan and cleanup support cancellation; export intentionally completes before close. Recovery may complete before close.
- Existing report release on window close clears snapshots, selection models, and storage analysis.

These observations are limited to inspected source paths. Native lifecycle stress testing, actual RSS measurements, repeated dense-duplicate workloads, VoiceOver and final release acceptance remain open. No changes to filesystem safety, cleanup eligibility, recovery service, dependency pins, binary distribution or licenses.

CI and ARM64 build are required before merge. Native Cocoa E2E are still required for final release acceptance.
