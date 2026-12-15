# StorageCleaner

English · [Русский](README.md)

<img src="assets/app_icon.png" alt="StorageCleaner" width="96">

[![CI](https://github.com/Alexander6Shevtsov/StorageCleaner/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/Alexander6Shevtsov/StorageCleaner/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/Python-3.14-blue)
![Platform](https://img.shields.io/badge/Platform-macOS-lightgrey)
![License](https://img.shields.io/badge/License-MIT-green)

A desktop utility for local, read-only storage analysis, exact duplicate detection, confirmed cleanup and ZIP content comparison.

**Version 1.1.0 · Python 3.14.x · PySide6 / Qt Widgets · macOS Apple Silicon**

## Features

- Scan your Mac, selected folders, or external drives in the Qt interface.
- Identify exact duplicates by file size and SHA-256.
- Select individual copies or extra copies in one or all groups, review the plan, and confirm the move to Trash.
- Compare ZIP contents without extracting files to disk.
- Estimate potential logical space savings; search, filter and sort results.
- Run scans in the background with progress reporting and cancellation.
- Export JSON and Markdown reports without overwriting existing files.
- Switch between light, dark and system themes; persist preferences.

## Screenshots

These screenshots show version 1.1.0 with synthetic demo data. Local paths and session timestamps are redacted. Click any screenshot to view it at full size.

<table>
  <tr>
    <td width="50%" align="center">
      <a href="docs/screenshots/main-window.png"><img src="docs/screenshots/main-window.png" alt="Main window" width="420"></a><br>
      <strong>Main window</strong>
    </td>
    <td width="50%" align="center">
      <a href="docs/screenshots/storage-analysis.png"><img src="docs/screenshots/storage-analysis.png" alt="Storage analysis results" width="420"></a><br>
      <strong>Storage analysis results</strong>
    </td>
  </tr>
  <tr>
    <td width="50%" align="center">
      <a href="docs/screenshots/duplicate-groups.png"><img src="docs/screenshots/duplicate-groups.png" alt="Duplicate groups" width="420"></a><br>
      <strong>Duplicate groups</strong>
    </td>
    <td width="50%" align="center">
      <a href="docs/screenshots/zip-comparison.png"><img src="docs/screenshots/zip-comparison.png" alt="ZIP archive comparison" width="420"></a><br>
      <strong>ZIP archive comparison</strong>
    </td>
  </tr>
  <tr>
    <td width="50%" align="center">
      <a href="docs/screenshots/cleanup-confirmation.png"><img src="docs/screenshots/cleanup-confirmation.png" alt="Confirmation before moving selected copies to Trash" width="420"></a><br>
      <strong>Cleanup confirmation</strong>
    </td>
    <td width="50%" align="center">
      <a href="docs/screenshots/recovery-journal.png"><img src="docs/screenshots/recovery-journal.png" alt="Cleanup journal with available recovery actions" width="420"></a><br>
      <strong>Journal and recovery</strong>
    </td>
  </tr>
  <tr>
    <td width="50%" align="center">
      <a href="docs/screenshots/light-theme.png"><img src="docs/screenshots/light-theme.png" alt="Light theme" width="420"></a><br>
      <strong>Light theme</strong>
    </td>
    <td width="50%" align="center">
      <a href="docs/screenshots/dark-theme.png"><img src="docs/screenshots/dark-theme.png" alt="Dark theme" width="420"></a><br>
      <strong>Dark theme</strong>
    </td>
  </tr>
</table>

## Engineering

| Area | Implementation |
|---|---|
| Analysis | Independent scanning, hashing and ZIP comparison core |
| Data and services | Separate models, cleanup planning, safety checks, Trash and report export |
| UI | PySide6 / Qt Widgets, Qt Model-View, QThread; Tkinter fallback |
| Testing | unittest and Qt Test cover analysis, cleanup and the interface on Python 3.14.10 |
| CI | GitHub Actions for Python 3.14.10 on push and pull request |
| Packaging | PyInstaller onedir, ARM64 app bundle and DMG, ad-hoc signature and SHA-256 verification |

## Run from source

Python 3.14.x is the supported series. The `.python-version` file pins CPython 3.14.10 for CI and reproducible builds. The pinned Qt binaries declare macOS 26.0 as their technical minimum; the local packaged app was tested on macOS 27.2.1.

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

If macOS restricts access, the scan continues and lists skipped paths and reasons under **Reports → Errors and limitations**. If needed, go to **System Settings → Privacy & Security → Full Disk Access**, enable access for StorageCleaner, and restart the app. Running from source may require granting access to the application that launches Python. [Apple’s file access documentation](https://support.apple.com/en-mide/guide/security-pdf/secddd1d86a6/1/web/1)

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

The SQLite journal lives at `~/Library/Application Support/StorageCleaner/operations.sqlite3`. The app records the confirmed plan and its checkpoints before changing files. On the next launch, it reconciles interrupted operations and reports them. A transfer with an unconfirmed Trash result remains for manual review.

Open **Duplicates → Journal and recovery** and select one or more records. Files can be restored directly from the system Trash on internal and external APFS volumes. The open journal refreshes availability in the background. When multiple records refer to one file or destination, the newest available record takes precedence. **Restore all available** is enabled whenever at least one entry is available and asks for confirmation. The app verifies the volume UUID, inode, metadata and SHA-256. An occupied destination leaves the file in Trash and the journal explains the refusal. Restoring files refreshes the journal, counts and scan results.

Finder’s **Put Back** command returns the file to the intermediate folder from which the app moved it to Trash. When the journal shows the file is available from the recovery folder, select **Restore to original path**.

Use **Choose an unlisted file…** to select a file from an older recovery folder and confirm its destination. The app leaves recovery directories in place, including empty ones. Set `STORAGECLEANER_COCOA_EXTERNAL_ROOT` to a writable test directory on an external APFS volume to include the external-volume E2E case.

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

The project source is available under [MIT](LICENSE). Qt, PySide6 and Shiboken are used under LGPLv3; see [third-party notices](docs/THIRD_PARTY_NOTICES.md), [library source retrieval](docs/LGPL_SOURCES.md) and [relinking instructions](docs/LGPL_RELINKING.md).

Local and cloud packaging have been verified, but the public DMG is not released. Complete corresponding source and attribution checks remain open; Developer ID signing and notarization are not completed. See the distribution audit for the current limitations.
