# StorageCleaner

English · [Русский](README.md)

<img src="assets/app_icon.png" alt="StorageCleaner" width="96">

[![CI](https://github.com/Alexander6Shevtsov/StorageCleaner/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/Alexander6Shevtsov/StorageCleaner/actions/workflows/ci.yml)
![Python 3.14](https://img.shields.io/badge/Python-3.14-blue)
![Apple Silicon](https://img.shields.io/badge/macOS-Apple%20Silicon-lightgrey)
[![MIT](https://img.shields.io/badge/License-MIT-green)](LICENSE)

A macOS desktop utility for local storage analysis, exact duplicate detection, and moving extra copies to the system Trash. Analysis does not modify file contents. Cleanup requires reviewing and confirming a plan.

**In development: 1.1.0.** [v1.1.0-rc.1](https://github.com/Alexander6Shevtsov/StorageCleaner/releases/tag/v1.1.0-rc.1) is a source-only prerelease. Stable 1.1.0 and a public DMG have not been released.

## Features

- **Storage analysis:** scan the Mac, selected folders, or connected physical drives. Browse large files, folder sizes, and reasons files were skipped. Search, filter, sort, and reveal files in Finder.
- **Exact duplicates:** fast mode narrows candidates by size and sampled regions of large files, then checks the full SHA-256. Full inventory with SHA-256 is also available. Before moving a file, the app revalidates both copies, including a byte-for-byte comparison.
- **ZIP comparison:** compare archive contents without extracting files to disk. Equal contents alone do not make byte-different ZIP archives eligible for cleanup.
- **Cleanup and recovery:** select files or extra copies in groups, preview the plan, move to Trash, cancel remaining transfers, and restore files through the SQLite journal.
- **Reports and accessibility:** background scans with progress and cancellation, JSON and Markdown export without overwriting existing files, and light, dark, and system themes. A named checkbox supports keyboard selection; cancelling confirmation returns focus to the Trash button.

## Interface

The four screens below use synthetic data. [More screenshots and workflows](docs/UI_UX_AUDIT.md#скриншоты).

<table>
  <tr>
    <td width="50%" align="center"><a href="docs/ui-ux-screenshots/scan-light.png"><img src="docs/ui-ux-screenshots/scan-light.png" alt="Scan" width="420"></a><br>Scan</td>
    <td width="50%" align="center"><a href="docs/ui-ux-screenshots/results-light.png"><img src="docs/ui-ux-screenshots/results-light.png" alt="Results" width="420"></a><br>Results</td>
  </tr>
  <tr>
    <td width="50%" align="center"><a href="docs/ui-ux-screenshots/recovery-dark.png"><img src="docs/ui-ux-screenshots/recovery-dark.png" alt="Recovery" width="420"></a><br>Recovery</td>
    <td width="50%" align="center"><a href="docs/ui-ux-screenshots/settings-dark.png"><img src="docs/ui-ux-screenshots/settings-dark.png" alt="Settings" width="420"></a><br>Settings</td>
  </tr>
</table>

## Architecture

| Layer | Responsibility |
|---|---|
| `core/`, `models/` | APFS scanning, hashing, ZIP analysis, and models for files, reports, and operations. |
| `services/` | Cleanup plan creation and validation, Foundation Trash integration, SQLite journaling, recovery, and export. |
| `qt_ui/` | PySide6 and Qt Widgets, Qt Model/View, and keyboard navigation. Scanning and preparation of large selection operations run in QThread; the UI thread receives the checked result. |
| `ui/`, `packaging/macos/` | Tkinter fallback for folder analysis and reports; standalone ARM64 packaging with PyInstaller, bundle and SHA-256 verification, and an SBOM. |
| `tests/`, `tools/` | unittest, Qt Test, native Cocoa scenarios, and benchmarks. |

[PR #38](https://github.com/Alexander6Shevtsov/StorageCleaner/pull/38) preserves duplicate selection across sorting. [PR #39](https://github.com/Alexander6Shevtsov/StorageCleaner/pull/39) shares a report index between the UI and the cleanup plan. [PR #40](https://github.com/Alexander6Shevtsov/StorageCleaner/pull/40) eliminates redundant PNG loading for the Dock when macOS can use the icon declared in the bundle. Source runs and incomplete bundles retain the fallback.

## Run from source

The target for the Qt app and standalone build is **macOS on Apple Silicon (ARM64)**. Source runs use Python 3.14.x; `.python-version` pins CPython 3.14.11 for CI and packaging. `requirements-qt.txt` pins PySide6 Essentials and Shiboken 6.12.1. The standalone app does not need a separate Python installation.

**macOS 26.0** is the technical minimum declared by the app and bundled ARM64 binaries. Local functional acceptance was performed on **macOS 27.3**. The full native workflow has **not** been verified on exactly macOS 26.0; CI on a `macos-26` runner is not a substitute.

```bash
python3.14 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements-qt.txt
python -B main_qt.py
```

With Tk installed, `python -B main.py` opens the fallback interface for folder analysis and reports, not cleanup. [Build the ARM64 app and DMG](docs/MACOS_BUILD.md)

## File safety

1. **Writes are limited to eligible locations.** Cleanup requires a fresh scan of explicitly selected folders on a writable local APFS volume with ownership enabled. Automatic scans do not authorize writes. Volumes with ownership disabled can be scanned, but the app refuses cleanup and recovery on them. Links, packages, system and cloud directories, dataless cloud files, and files whose permissions or metadata cannot be verified are excluded from cleanup.
2. **Both copies are revalidated before moving a file.** The app checks paths, volume identity, inode, size, SHA-256, and metadata. A change after scanning blocks that transfer. The default **metadata-aware** mode keeps one copy of each distinct variant. **By content** allows differences only in the system-managed last-opened attributes `com.apple.lastuseddate` and `com.apple.lastuseddate#PS`. Resource forks, Finder tags, and security attributes are not ignored.
3. **The journal is written before file operations.** SQLite records the plan and its checkpoints. Foundation receives the verified file for transfer to the system Trash, and the app checks the result. Unconfirmed transfers remain flagged for review. Recovery rechecks identity and metadata and never overwrites an occupied destination. Interrupted operations are reconciled on restart. Journal: `~/Library/Application Support/StorageCleaner/operations.sqlite3`.

The app does not permanently delete files or empty the Trash. Locks are advisory: a process running as the same user can still change a file between system calls. Logical duplicate size is not a prediction of physical space reclaimed; APFS clones and snapshots may share or retain blocks. Moving files to Trash does not free space by itself. Reports may contain paths, hashes, and ZIP entry names; review them before sharing.

[Scan scope and exclusions](docs/MAC_WIDE_SCAN.md) · [APFS space accounting](docs/STORAGE_ANALYSIS.md) · [Foundation Trash API](https://developer.apple.com/documentation/foundation/filemanager/trashitem%28at%3Aresultingitemurl%3A%29)

## Performance

**Packaged app cold start.** Apple M1 Pro, macOS 27.3, Cocoa ARM64. Thirty fresh processes per configuration, balanced launch order, no forced filesystem cache flush. Times are to the **first visible window**, not to the first successful user action.

| Build | Median | P95 | Maximum |
|---|---:|---:|---:|
| Control DMG (`f8f4e47`, previous revision) | 909.48 ms | 971.22 ms | 1053.90 ms |
| Accessibility only | 926.34 ms | 1027.19 ms | 1049.56 ms |
| Accessibility + Dock optimization | **823.62 ms** | **876.55 ms** | 1194.07 ms |

Median peak RSS changed from **209.47 to 175.65 MiB** versus the control. Cache conditions varied; a separate source-level A/B measured about **109 ms** for the redundant icon load. [Measurements in PR #40](https://github.com/Alexander6Shevtsov/StorageCleaner/pull/40)

**Post-launch workloads.** PR #39 ran five independent Cocoa trials on each of two profiles with 100,000 synthetic files. Maximum sorting time including event processing was **27.3 ms** for one group and **47.0 ms** for 50,000 pairs; the longest heartbeat intervals in those workloads were **91.1** and **89.5 ms**. On the PR #40 candidate, sorting topped out at **26.63 ms** and the heartbeat interval at **92.99 ms** across the 100,000-record duplicate and inventory profiles. These are model and UI measurements with synthetic data, not real-file throughput. [PR #39](https://github.com/Alexander6Shevtsov/StorageCleaner/pull/39) · [Benchmark tooling and historical results](docs/DENSE_DUPLICATE_BENCHMARK.md)

**Known acceptance limitation:** one full heartbeat interval of **165.46 ms** was recorded after the UI was ready, exceeding the **≤100 ms** target. The cause was not established. Repeated diagnostic runs did not reproduce it, which does not establish that the overall criterion has passed. Investigation is paused. [Limitation recorded in PR #40](https://github.com/Alexander6Shevtsov/StorageCleaner/pull/40)

## Verification

- [Post-merge CI on `main`](https://github.com/Alexander6Shevtsov/StorageCleaner/actions/runs/50657765522): **440 tests passed**; one native module was skipped in the offscreen run. The separate [macOS ARM64 build and bundle audit](https://github.com/Alexander6Shevtsov/StorageCleaner/actions/runs/50657350163) passed.
- **Local Cocoa ARM64:** 15 end-to-end file-operation scenarios passed. A separate internal APFS fixture passed 10 Finder cycles: 50 moves and 50 restores with paths, inode, SHA-256, and original extended attributes checked. The standalone candidate was also checked for keyboard selection via the checkbox, cancellation, and focus restoration. Manual VoiceOver testing was not performed. Two move/recovery scenarios on eligible external APFS with ownership enabled were not part of this run.

```bash
QT_QPA_PLATFORM=offscreen python -B -W error -m unittest discover -v
QT_QPA_PLATFORM=cocoa STORAGECLEANER_RUN_COCOA_E2E=1 \
  python -B -W error -m unittest -v tests.test_cleanup_cocoa
```

Run the Cocoa command in a macOS desktop session with isolated test data. Finder and external-volume scenarios require dedicated fixtures. [CI details](docs/CI.md)

## License and distribution

StorageCleaner’s own code is [MIT-licensed](LICENSE). Qt, PySide6, and Shiboken are used under LGPLv3. Notices and license texts are available in the [documentation](docs/THIRD_PARTY_NOTICES.md) and under **Settings → Licenses**.

Local DMGs and CI builds are for verification, not public installation. The existing control DMG was built from the previous revision [`f8f4e47`](https://github.com/Alexander6Shevtsov/StorageCleaner/commit/f8f4e47447265b2f7d4f8de7f198638bbb403e85) and does not represent current `main`. Public distribution still requires confirming corresponding sources and attribution, verifying that LGPL libraries can be replaced in the final signed bundle, and resolving the [dependency security audit](https://github.com/Alexander6Shevtsov/StorageCleaner/issues/18). Developer ID, Hardened Runtime, notarization, and testing the final bundle with Gatekeeper are still required for normal distribution.

[Distribution audit](docs/DISTRIBUTION_COMPLIANCE.md) · [Corresponding sources](docs/LGPL_SOURCES.md) · [Replacing LGPL libraries](docs/LGPL_RELINKING.md) · [Qt provenance](docs/QT_PROVENANCE.md)
