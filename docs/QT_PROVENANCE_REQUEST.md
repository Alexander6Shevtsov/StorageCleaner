# PySide6 6.12.1 macOS universal2 wheels — remaining build and source records

Hello Qt for Python and Qt release engineering teams,

We are preparing the LGPLv3 corresponding source for the macOS ARM64
distribution of StorageCleaner 1.0.0. It uses only these two PyPI wheels.

| Wheel uploaded on 1 December 2026 | SHA-256 |
|---|---|
| `pyside6_essentials-6.12.1-cp310-abi3-macosx_14_0_universal2.whl` | `57145211a3d42fef0e03053e2e95558e9f46e719a7144533b04d50820666c66c` |
| `shiboken6-6.12.1-cp310-abi3-macosx_14_0_universal2.whl` | `65674daaf4722d392c7d01859bf26a38e878a7a7d9d49ae2a8eba49ff70df084` |

We matched the wheels' eight Qt frameworks and plugins to the public
macOS Qt 6.12.1 Installer packages `6.12.1-0-202611180803*` by ARM64
Mach-O UUID and the SHA-256 of all 168 file-backed sections. The exact
QtBase and QtSvg tag:value SPDX documents were recovered from those
packages and match the `ExternalDocumentRef` hashes in Essentials.
They identify QtBase commit `5af1a37e31a869cd6eb8a73d82e2c71a450e6634`
and QtSvg commit `ce2d9787bf7c6e4d9ab79b33b99ebbcfec7aef00`.
Representative ARM64 UUIDs are `5a81f078-cc3c-3bbb-a8c8-d7ef906a2c36`
(QtCore), `4273eb66-4e87-3f30-b39e-8604c19d40bc` (QtGui),
`1f11f96f-42e0-3280-b532-b09c41744fb2` (QtCore binding) and
`1fce4b30-4bfe-396b-bfaa-babe9af0a70` (Shiboken runtime).
The wheel SPDX file hashes also match the nine PySide and Shiboken
Mach-O files we use. Coin integration `1795770904` contains a
`macos-universal-on-arm64` build with work item key
`8302948995f518e5ff3532096eeba9c4f6d35cef` at the `v6.12.1` tag
commit `64a6b68ee0c82fe10e73235113f6362593c33a9a`. The public log for
`build_1795770933` lists all 2,883 Essentials ZIP entries and all 64
Shiboken ZIP entries in the same order as the published wheels. The
build dates in both wheels fall within that run. It records consumption
of QtBase `build_1794834832` and QtSvg `build_1794854387`. We located
the public configure commands and build logs. The public archive URL
for the PySide work item returned HTTP 404.
[PySide and Shiboken log](https://testresults.qt.io/logs/pyside/pyside-setup/612082d3f8484dc82ecd7764106b41bf0b9fdc39/MacOSMacOS_26arm64MacOSMacOS_26x86_64-arm64Clangqtci-macos-26-arm-105-b8197aGenerateSBOM_Packaging_Sccache_UseConfigure_VerifySBOM_WarningsAreErrors/8302948995f518e5ff3532096eeba9c4f6d35cef/build_1795770933/log.txt.gz) ·
[QtBase log](https://testresults.qt.io/logs/qt/qtbase/08185504bc49482d6d7a45b0ebf19be1262b8f08/MacOSMacOS_26arm64MacOSMacOS_26x86_64-arm64Clangqtci-macos-26-arm-105-b8197aGenerateSBOM_Packaging_Sccache_UseConfigure_VerifySBOM_WarningsAreErrors/4922086584a0476d4d67ea6af89ade1c2fd6bc48/build_1794834832/log.txt.gz) · [QtSvg log](https://testresults.qt.io/logs/qt/qtsvg/520a90914dbe8e53f5e7f83c7072a332c820d334/MacOSMacOS_26arm64MacOSMacOS_26x86_64-arm64Clangqtci-macos-26-arm-105-b8197aGenerateSBOM_Packaging_Sccache_UseConfigure_VerifySBOM_WarningsAreErrors/a01ce9f59b2e0cf5f012e249918f3246058e6176/build_1794854387/log.txt.gz)

Could you provide or point us to the following records for these exact
wheels and the ARM64 binaries within them?

1. A release manifest, output archive, or producer confirmation linking
   the two PyPI SHA-256 values to `build_1795770933` or to the correct
   run. Please identify any processing after that run. The Installer
   SPDX `FileChecksum` values for the Qt framework and plugin Mach-O
   files differ from the final Installer bytes. Which packaging stage
   do those checksums cover?
2. Any source overlays or patches applied to the shipped Qt and
   Qt for Python targets after checkout, and any scripts or inputs
   required beyond the public release archives and recorded commands.
   The PySide log names a static libclang under
   `/usr/local/libclang-20.1.0`, a patched build interpreter CPython
   3.13.7 and the NumPy 2.4.6 ARM64 wheel. Please identify the exact
   libclang artifact and any build interpreter or other changes that
   affect the generated C++ bindings or embedded Shiboken signature
   files. Please provide the source or generation recipe for any
   inputs omitted from the archives.
3. An ARM64 link map or equivalent target-level inventory for
   QtCore, QtDBus, QtGui, QtNetwork, QtSvg, QtWidgets, the two plugins
   and the shipped PySide/Shiboken runtimes. Please identify any
   applicable third-party notices beyond the scoped SPDX and source
   attributions. We have the release source archives and Public Suffix
   List revision `e452c7058d6946bd76952b128c12f5ce87a5acb8`. What
   additional build or installation materials, if any, are required
   to build interface-compatible replacements for those ARM64 files?

References to existing records or an official download location would
be sufficient. Thank you for your help.
