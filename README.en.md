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
- **Scan progress:** file count, size, error count, and skipped count use fixed positions and tabular digits. Elapsed time is shown in whole seconds without changing internal timing precision. The layout adapts to a narrower window, not to changes in the displayed numbers.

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

1. **Writes are limited to eligible locations.** Cleanup requires a fresh scan of explicitly selected folders on a writable local APFS volume with ownership enabled. Automatic scans do not authorize writes. Volumes with ownership disabled (`MNT_IGNORE_OWNERSHIP`) can be scanned, but the app refuses cleanup and recovery on them. Links, packages, system and cloud directories, dataless cloud files, and files whose permissions or metadata cannot be verified are excluded from cleanup.
2. **Both copies are revalidated before moving a file.** The app checks paths, volume identity, inode, size, SHA-256, and metadata. A change after scanning blocks that transfer. The default **metadata-aware** mode keeps one copy of each distinct variant. **By content** allows differences only in the system-managed last-opened attributes `com.apple.lastuseddate` and `com.apple.lastuseddate#PS`. Resource forks, Finder tags, and security attributes are not ignored.
3. **The journal is written before file operations.** SQLite records the plan and its checkpoints. Foundation receives the verified file for transfer to the system Trash, and the app checks the result. Unconfirmed transfers remain flagged for review. Recovery rechecks identity and metadata and never overwrites an occupied destination. Interrupted operations are reconciled on restart. Journal: `~/Library/Application Support/StorageCleaner/operations.sqlite3`.

The app does not permanently delete files or empty the Trash. Locks are advisory: a process running as the same user can still change a file between system calls. Logical duplicate size is not a prediction of physical space reclaimed; APFS clones and snapshots may share or retain blocks. Moving files to Trash does not free space by itself. Reports may contain paths, hashes, and ZIP entry names; review them before sharing.

[Scan scope and exclusions](docs/MAC_WIDE_SCAN.md) · [APFS space accounting](docs/STORAGE_ANALYSIS.md) · [Foundation Trash API](https://developer.apple.com/documentation/foundation/filemanager/trashitem%28at%3Aresultingitemurl%3A%29)

## Performance

**Cold start from DMG.** December 22, 2026, MacBook Pro M1 Pro, macOS 27.3, Cocoa ARM64. Thirty launches per image in balanced AB/BA pairs. Each trial started a new process with a separate state directory. The macOS filesystem cache was not forcibly cleared. Times run from the LaunchServices request to the **first visible window**, not to readiness for interaction. P95 uses the nearest-rank method; all observations were retained. Peak RSS was sampled during launch and for a short interval after the window appeared.

| Build | Median, ms | P95, ms | Maximum, ms | Peak RSS: median / P95 / max, MiB |
|---|---:|---:|---:|---:|
| Previous control DMG (`5d94e77`) | 779.58 | 805.79 | 1926.13 | 175.19 / 176.11 / 176.33 |
| Primary local DMG (`40478fa`) | 784.67 | 813.69 | 1150.80 | 175.42 / 176.62 / 176.98 |

Both builds met the median (≤850 ms) and P95 (≤1200 ms) targets. In this series, `40478fa` was 5.09 ms higher at the median and 7.90 ms higher at P95. Individual maxima do not establish a speedup. [Historical measurements and the Dock icon change in PR #40](https://github.com/Alexander6Shevtsov/StorageCleaner/pull/40)

**Post-launch workloads.** The 100,000-record synthetic benchmarks ran separately from the DMG on both source revisions in Qt/Cocoa ARM64. Each build had five runs per duplicate profile and three for the file inventory. Duplicate sorting includes event processing. Heartbeat is the maximum raw interval between timer firings in the measured working phases.

| Profile | Max sorting time `5d94e77` → `40478fa`, ms | Max working heartbeat `5d94e77` → `40478fa`, ms |
|---|---:|---:|
| One large group | 28.26 → 26.72 | 86.58 → 81.12 |
| 50,000 pairs | 44.83 → 48.26 | 78.42 → 80.89 |
| File inventory | 24.89 → 24.89 | 56.79 → 45.91 |

Separate from working phases, `40478fa` reached 87.24 ms while preparing and applying the duplicate report, and 303.98 ms while opening the window and building synthetic data in the harness. [Benchmark tooling and historical results](docs/DENSE_DUPLICATE_BENCHMARK.md)

**Known acceptance limitation:** a full heartbeat interval of **165.46 ms** was previously recorded after the UI was ready, exceeding the **≤100 ms** target. The cause was not established. The new measurements on these profiles do not establish that the overall criterion has passed. Investigation is paused. [Limitation recorded in PR #40](https://github.com/Alexander6Shevtsov/StorageCleaner/pull/40)

## Verification

- **Local acceptance of `40478fa`:** 444 tests passed offscreen, with one native module skipped as expected in this mode. Seven targeted Cocoa tests passed: four for scan statistics and three existing tests for scanning, cancellation, and theme switching.
- **Stable scan statistics:** 16,424 synthetic updates across two themes, two window sizes (850 × 620 and 1040 × 730), and Russian/English labels. Changes in digit count and overflow did not move elements or change the block height; the model still emitted fractional seconds. English labels were exercised using a test translation for this block only. The app does not have full English localization.
- **Standalone app from the DMG:** launched normally via LaunchServices with an empty `PATH` and used its bundled Python and Qt/Cocoa. A full inventory of 24,000 synthetic files confirmed updating counters and a whole-second display. A separate five-file fixture verified two duplicate groups, filtering, bulk selection, and focus restoration after Escape. After moving two copies to Trash and restarting, the journal entries retained their IDs. Both copies were restored, with paths, inode, size, SHA-256, and the test extended attribute verified.
- **Verification limits:** manual VoiceOver testing was not performed. Finder cycles on external APFS with ownership enabled and direct recovery from the Trash on that volume were not tested. The previous revision `5d94e77` passed 10 internal APFS cycles (50 moves and 50 restores).
- [PR #41](https://github.com/Alexander6Shevtsov/StorageCleaner/pull/41) was merged after its checks passed. [Automatic CI for `40478fa`](https://github.com/Alexander6Shevtsov/StorageCleaner/actions/runs/51016119110) passed. This was separate from local DMG acceptance.

```bash
QT_QPA_PLATFORM=offscreen python -B -W error -m unittest discover -v
QT_QPA_PLATFORM=cocoa STORAGECLEANER_RUN_COCOA_E2E=1 \
  python -B -W error -m unittest -v tests.test_cleanup_cocoa
```

Run the Cocoa command in a macOS desktop session with isolated test data. Finder and external-volume scenarios require dedicated fixtures. [CI details](docs/CI.md)

## License and distribution

StorageCleaner’s own code is [MIT-licensed](LICENSE). Qt, PySide6, and Shiboken are used under LGPLv3. Notices and license texts are available in the [documentation](docs/THIRD_PARTY_NOTICES.md) and under **Settings → Licenses**.

The primary control image for local use and testing was built from [`40478fa`](https://github.com/Alexander6Shevtsov/StorageCleaner/commit/40478fab96ad6ec29b4a2d2ace712a94a9b2fdfb). The previous [`5d94e77`](https://github.com/Alexander6Shevtsov/StorageCleaner/commit/5d94e77474df97a26af406becd364f02e7e718eb) and [`f8f4e47`](https://github.com/Alexander6Shevtsov/StorageCleaner/commit/f8f4e47447265b2f7d4f8de7f198638bbb403e85) images were preserved unchanged for comparison. The new image passed local checks on macOS 27.3 but is not intended for public installation. Ad hoc signing was verified for the `StorageCleaner.app` bundle inside the image; the DMG itself is unsigned. No DMG has been publicly released.

Public distribution still requires confirming Corresponding Source and attribution for Qt, PySide6, and Shiboken, verifying that LGPL libraries can be replaced in the final signed bundle, and resolving the [dependency security audit](https://github.com/Alexander6Shevtsov/StorageCleaner/issues/18). Developer ID, Hardened Runtime, notarization, and testing the final bundle with Gatekeeper are still required for normal distribution.

[Distribution audit](docs/DISTRIBUTION_COMPLIANCE.md) · [Corresponding sources](docs/LGPL_SOURCES.md) · [Replacing LGPL libraries](docs/LGPL_RELINKING.md) · [Qt provenance](docs/QT_PROVENANCE.md)
