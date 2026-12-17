# StorageCleaner

English · [Русский](README.md)

<img src="assets/app_icon.png" alt="StorageCleaner" width="96">

[![CI](https://github.com/Alexander6Shevtsov/StorageCleaner/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/Alexander6Shevtsov/StorageCleaner/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/Python-3.14-blue)
![Platform](https://img.shields.io/badge/Platform-macOS-lightgrey)
![License](https://img.shields.io/badge/License-MIT-green)

A desktop utility for local, read-only storage analysis, exact duplicate detection, confirmed cleanup and ZIP content comparison.

**Development version: 1.1.0 · Python 3.14.x · PySide6 / Qt Widgets · macOS Apple Silicon**

The [v1.1.0-rc.1 source release](https://github.com/Alexander6Shevtsov/StorageCleaner/releases/tag/v1.1.0-rc.1) is available for evaluation. The current `main` branch contains further improvements; fresh native acceptance and public DMG distribution remain pending.

## Features

- Start with a fast internal-drive scan, or choose folders or external drives. Cleanup requires a fresh scan of explicitly selected folders.
- Identify exact duplicates by file size and SHA-256.
- Select individual copies or extra copies in one or all groups, review the plan, and confirm the move to Trash.
- Compare ZIP contents without extracting files to disk.
- See the logical size of duplicate copies and search, filter and sort results.
- Find large files by size, name, extension and path. Browse folder sizes level by level.
- Run scans in the background with progress reporting and cancellation.
- Export JSON and Markdown reports without overwriting existing files, requesting owner-only POSIX mode `0600`.
- Switch between light, dark and system themes; persist preferences.

## Screenshots

The four Qt sections with synthetic data. [Both themes for every screen](docs/UI_UX_AUDIT.md#скриншоты).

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

## Engineering

| Area | Implementation |
|---|---|
| Analysis | Independent scanning, hashing and ZIP comparison core |
| Data and services | Separate models, cleanup planning, safety checks, Trash and report export |
| UI | PySide6 / Qt Widgets, Qt Model-View, QThread; Tkinter fallback |
| Testing | unittest and Qt Test cover analysis, cleanup and the interface on Python 3.14.11 |
| CI | GitHub Actions for Python 3.14.11 on push and pull request |
| Packaging | PyInstaller onedir, ARM64 app bundle and DMG, ad-hoc signature and SHA-256 verification |

## Run from source

Python 3.14.x is the supported series. The `.python-version` file pins CPython 3.14.11 for CI and reproducible builds. The pinned Qt binaries declare macOS 26.0 as their technical minimum; the local packaged app was tested on macOS 27.2.1.

```bash
python3.14 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements-qt.txt
python -B main_qt.py
```

The optional Tkinter interface supports folder scans and reports. Use Qt for all scan scopes and cleanup.

```bash
python -B main.py
```

### Scan scope and depth

**Whole Mac** scans eligible internal volumes and defaults to fast duplicate detection. **Selected folders** accepts one or more explicit roots. **External drives** scans eligible connected physical drives. You can independently select full SHA-256 hashing and enable ZIP content analysis.

In **Results**, **Large files** shows logical size, allocated space, location and modification date, with actions to copy a path or reveal a file in Finder. **Folders** shows the size and share of each directory in the scanned inventory. APFS container free space is displayed separately when available. [Size accounting, screenshots and benchmarks](docs/STORAGE_ANALYSIS.md)

If macOS restricts access, the scan continues and lists skipped paths and reasons under **Results → Limitations**. If needed, go to **System Settings → Privacy & Security → Full Disk Access**, enable access for StorageCleaner, and restart the app. Running from source may require granting access to the application that launches Python. [Apple’s file access documentation](https://support.apple.com/en-mide/guide/security-pdf/secddd1d86a6/1/web/1)

Cleanup requires a current scan of explicitly selected folders and the existing file safety checks. [macOS scanning and APFS](docs/MAC_WIDE_SCAN.md)

Run the tests in an environment with Qt and Tkinter installed:

```bash
QT_QPA_PLATFORM=offscreen python -B -W error -m unittest discover -v
```

Run the Cocoa acceptance tests from a macOS desktop session with the system Trash available. Each scenario creates its own fixtures and restores only those files from Trash.

```bash
QT_QPA_PLATFORM=cocoa STORAGECLEANER_RUN_COCOA_E2E=1 \
  python -B -W error -m unittest -v tests.test_cleanup_cocoa
```

## Project structure

| Path | Purpose |
|---|---|
| `core/` | Scanning, hashing, ZIP analysis and cleanup safety checks |
| `models/` | Data models |
| `services/` | Cleanup planning, Trash handling and report export |
| `qt_ui/` | Primary Qt interface |
| `ui/` | Tkinter fallback |
| `tests/` | Automated tests |
| `tools/` | Diagnostics and benchmarks |
| `packaging/macos/` | Build and verification scripts |
| `docs/` | Engineering documentation |

## Safety and limitations

Scanning is read-only and processes data locally. On the **Duplicates** page, check individual files or let the app select extra copies. For each distinct variant, the app keeps the copy with the earliest modification time, with ties broken by lexical ordering of absolute paths. You can choose a different keeper within the same variant. Select an excluded row to see the full reason and the names of differing attributes.

- **Strict** is the default. It compares size, SHA-256, mode, owner, group, flags and every extended attribute, and selects extra copies independently within each variant.
- **By content** allows differences only in the system-managed last-opened timestamp `com.apple.lastuseddate` or `com.apple.lastuseddate#PS`. Finder and Spotlight can display different dates. The confirmation shows a warning and identifies each pair with those differences. [Spotlight last-used timestamp](https://developer.apple.com/documentation/coreservices/kmditemlastuseddate)

Both modes retain a copy for each distinct resource fork, Finder tags, Finder comments, FinderInfo, security attributes (`com.apple.macl`, provenance, quarantine) and unknown extended attributes. Before each transfer the app verifies both paths and rechecks file size, SHA-256, volume identity, inode and full metadata. A change after scanning blocks that transfer in either mode. ZIP archives with different bytes remain in content analysis.

Cleanup requires an eligible directory on a writable local APFS volume with ownership enabled. Links, packages, system and cloud directories, placeholders, files with extended ACLs, special flags or unverifiable metadata are excluded. The app calls the macOS system Trash through Foundation with a file reference bound to the verified inode. If the call fails, the app attempts to restore the file without overwriting anything. The app provides neither permanent deletion nor automatic emptying of Trash.

You can cancel the remaining transfers. The app refreshes the original scope and analysis settings after cleanup. Reported sizes are logical file sizes. Moving files to Trash does not itself free disk space.

### Journal and recovery

Exported reports can contain file names, ZIP entry names, hashes and error details. Review their contents before sharing. POSIX mode is not encryption and does not override ACLs or the rules of the selected storage or cloud service.

The SQLite journal lives at `~/Library/Application Support/StorageCleaner/operations.sqlite3`. The app records the confirmed plan and its checkpoints before changing files. On the next launch, it reconciles interrupted operations and reports them. A transfer with an unconfirmed Trash result remains for manual review.

Open **Recovery** and select one or more records. Files can be restored directly from the system Trash on internal and external APFS volumes. The open journal refreshes availability in the background. When multiple records refer to one file or destination, the newest available record takes precedence. **Restore all** is enabled whenever at least one entry is available and asks for confirmation. The app verifies the volume UUID, inode, metadata and SHA-256. An occupied destination leaves the file in Trash and the journal explains the refusal. Restoring files refreshes the journal, counts and scan results.

Finder’s **Put Back** command returns the file to the intermediate folder from which the app moved it to Trash. When the journal shows the file is available from the recovery folder, select **Restore selected**.

Use **Restore an unlisted file…** to select a file from an older recovery folder and confirm its destination. The app leaves recovery directories in place, including empty ones. Set `STORAGECLEANER_COCOA_EXTERNAL_ROOT` to a writable test directory on an external APFS volume to include the external-volume E2E case.

The app reads both copies again before and after the Foundation call. If it detects a change, it attempts to return the moved inode. The post-transfer check allows a new `com.apple.macl` system attribute, observed when macOS moves an item to Trash. File locks are advisory. A process running as the same user can still change or relocate a file between system calls. The app checks access to `/.vol` when binding a file reference to an inode and refuses cleanup or recovery if the reference cannot be verified. [macOS file references](https://developer.apple.com/documentation/corefoundation/cfurlcreatefilereferenceurl%28_%3A_%3A_%3A%29) · [Foundation Trash](https://developer.apple.com/documentation/foundation/filemanager/trashitem%28at%3Aresultingitemurl%3A%29) · [Dataless files on macOS](https://developer.apple.com/documentation/technotes/tn3150-getting-ready-for-data-less-files)

## Documentation and distribution

- [Architecture](docs/REFACTORING.md)
- [Qt migration](docs/UI_MIGRATION.md)
- [Benchmarks](docs/QT_BENCHMARK.md)
- [macOS scanning and APFS](docs/MAC_WIDE_SCAN.md)
- [CI](docs/CI.md)
- [macOS build](docs/MACOS_BUILD.md)
- [Distribution audit](docs/DISTRIBUTION_COMPLIANCE.md)
- [Qt provenance](docs/QT_PROVENANCE.md)
- [Latest dense-duplicate benchmarks](docs/DENSE_DUPLICATE_BENCHMARK.md)
- [Final acceptance checklist](docs/FINAL_ACCEPTANCE_CHECKLIST.md)
- [Open dependency security audit](https://github.com/Alexander6Shevtsov/StorageCleaner/issues/18)

The project source is available under [MIT](LICENSE). Qt, PySide6 and Shiboken are used under LGPLv3; see [third-party notices](docs/THIRD_PARTY_NOTICES.md), [library source retrieval](docs/LGPL_SOURCES.md) and [relinking instructions](docs/LGPL_RELINKING.md).

Local and cloud packaging have been verified, but the public DMG is not released. Complete corresponding source and attribution checks remain open; Developer ID signing and notarization are not completed. See the distribution audit for the current limitations.
