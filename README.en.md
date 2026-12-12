# StorageCleaner

English · [Русский](README.md)

<img src="assets/app_icon.png" alt="StorageCleaner" width="96">

[![CI](https://github.com/Alexander6Shevtsov/StorageCleaner/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/Alexander6Shevtsov/StorageCleaner/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/Python-3.13%20%7C%203.14-blue)
![Platform](https://img.shields.io/badge/Platform-macOS-lightgrey)
![License](https://img.shields.io/badge/License-MIT-green)

A desktop utility for local, read-only storage analysis, exact file duplicate detection and ZIP content comparison.

**Version 1.0.0 · Python 3.13 / 3.14 · PySide6 / Qt Widgets · macOS Apple Silicon**

## Features

- Scan multiple folders without modifying or deleting scanned files.
- Identify exact duplicates by file size and SHA-256.
- Compare ZIP contents without extracting files to disk.
- Estimate potential logical space savings; search, filter and sort results.
- Run scans in the background with progress reporting and cancellation.
- Export JSON and Markdown reports without overwriting existing files.
- Switch between light, dark and system themes; persist preferences.

## Screenshots

The interface uses synthetic demo data. Click any screenshot to view it at full size.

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
| Data and reporting | Separate models and export services |
| UI | PySide6 / Qt Widgets, Qt Model-View, QThread; Tkinter fallback |
| Testing | unittest and Qt Test; 235 tests per Python version in the latest local audit |
| CI | GitHub Actions for Python 3.13 and 3.14 on push and pull request |
| Packaging | PyInstaller onedir, ARM64 app bundle and DMG, ad-hoc signature and SHA-256 verification |

## Run from source

Use Python 3.13 or 3.14 in a virtual environment. The pinned Qt binaries declare macOS 26.0 as their technical minimum; the local packaged app was tested on macOS 27.2.1.

```bash
python -m pip install -r requirements-qt.txt
python -B main_qt.py
```

Optional Tkinter interface (requires Tkinter):

```bash
python -B main.py
```

Run the tests in an environment with Qt and Tkinter installed:

```bash
QT_QPA_PLATFORM=offscreen python -B -W error -m unittest discover -v
```

## Project structure

| Path | Purpose |
|---|---|
| `core/` | Scanning, hashing and ZIP analysis |
| `models/` | Data models |
| `services/` | Report preparation and export |
| `qt_ui/` | Primary Qt interface |
| `ui/` | Tkinter fallback |
| `tests/` | Automated tests |
| `tools/` | Diagnostics and benchmarks |
| `packaging/macos/` | Build and verification scripts |
| `docs/` | Engineering documentation |

## Safety and limitations

The scanner operates read-only and does not transmit files over the network. Symbolic links are skipped; unsupported or ambiguously encoded ZIP archives are excluded from content comparison. Estimated savings are logical sizes, not guaranteed freed disk blocks. Results are not deletion recommendations. Windows is not supported.

## Documentation and distribution

- [Architecture](docs/REFACTORING.md)
- [Qt migration](docs/UI_MIGRATION.md)
- [Benchmarks](docs/QT_BENCHMARK.md)
- [CI](docs/CI.md)
- [macOS build](docs/MACOS_BUILD.md)
- [Distribution audit](docs/DISTRIBUTION_COMPLIANCE.md)
- [Qt provenance](docs/QT_PROVENANCE.md)

The project source is available under [MIT](LICENSE). Qt, PySide6 and Shiboken are used under LGPLv3; see [third-party notices](docs/THIRD_PARTY_NOTICES.md), [library source retrieval](docs/LGPL_SOURCES.md) and [relinking instructions](docs/LGPL_RELINKING.md).

Local and cloud packaging have been verified, but the public DMG is not released. Complete corresponding source and attribution checks remain open; Developer ID signing and notarization are not completed. See the distribution audit for the current limitations.
