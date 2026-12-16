import argparse
import hashlib
import json
import os
import plistlib
import re
import subprocess
from pathlib import Path
from zipfile import ZipFile

from PyInstaller.archive.readers import CArchiveReader

from verify_bundle import MACHO_MAGIC, verify_matching_inventory


QT_SOURCES = "https://download.qt.io/official_releases/qt/6.12/6.12.1/submodules/"
PYSIDE_SOURCES = (
    "https://download.qt.io/official_releases/QtForPython/pyside6/PySide6-6.12.1-src/"
)
CPYTHON_VERSION = "3.14.11"
OPENSSL_VERSION = "3.5.10"
ZSTD_VERSION = "1.6.0"
PSL_SOURCE = ("https://raw.githubusercontent.com/publicsuffix/list/"
              "e452c7058d6946bd76952b128c12f5ce87a5acb8/public_suffix_list.dat")
QT_COPYRIGHT = "The Qt Company Ltd. and contributors"
PROJECT_URL = "https://github.com/Alexander6Shevtsov/StorageCleaner"
AUDITED_DMG = "49fb5d492a8aaaf399b7b3aefda7a015600a6b6ba7c05fec211b15fb564ba065"
AUDITED_BUNDLE_INVENTORY = "7b1b32229a10669be7974540e3cb14da055f996b48691b367c5157ca24e15354"
AUDITED_SHIBOKEN_PATH = "Contents/Frameworks/shiboken6/libshiboken6.abi3.6.12.dylib"
AUDITED_SHIBOKEN_SHA256 = "d9f87697d1fd48cbfa9e90e06c78dc8830280afed0671fc40ace6d2dace472a6"
QT_INSTALLER = (
    "https://download.qt.io/online/qtsdkrepository/mac_x64/desktop/"
    "qt6_6121/qt6_6121/qt.qt6.6121.clang_64/"
)


def digest(path: Path) -> list[dict]:
    with path.open("rb") as stream:
        return [{"alg": "SHA-256", "content": hashlib.file_digest(stream, "sha256").hexdigest()}]


def properties(namespace: str, values: dict) -> list[dict]:
    return [
        {"name": f"storagecleaner:{namespace}:{key}",
         "value": value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)}
        for key, value in values.items()
    ]


def library(reference: str, name: str, version: str, license_name: str,
            source: str, copyright_text: str, details: str) -> dict:
    return {
        "type": "library", "bom-ref": reference, "name": name, "version": version,
        "licenses": [{"license": {"name": license_name}}],
        "copyright": copyright_text,
        "externalReferences": [{"type": "source-distribution", "url": source}],
        "description": details,
    }


def bundled_libraries(*, historical: bool = False) -> list[dict]:
    python_version = "3.14.10" if historical else CPYTHON_VERSION
    openssl_version = "3.5.9" if historical else OPENSSL_VERSION
    zstd_version = "1.5.7" if historical else ZSTD_VERSION
    python_sources = f"https://www.python.org/ftp/python/{python_version}/Python-{python_version}.tar.xz"
    libraries = [
        library("qtbase", "Qt Base", "6.12.1", "LGPL-3.0-only and embedded third-party terms",
                QT_SOURCES, QT_COPYRIGHT, "QtCore, QtDBus, QtGui, QtNetwork, QtWidgets and two plugins."),
        library("qtsvg", "Qt SVG", "6.12.1", "LGPL-3.0-only and embedded third-party terms",
                QT_SOURCES, QT_COPYRIGHT, "QtSvg.framework."),
        library("qttranslations", "Qt Translations", "6.12.1", "LGPL-3.0-only (licenseRule.json)",
                QT_SOURCES, "Qt community", "Only qtbase_ru.qm. See archive licensing evidence in the audit."),
        library("pyside", "PySide6 Essentials (selected files)", "6.12.1", "LGPL-3.0-only",
                PYSIDE_SOURCES, QT_COPYRIGHT, "Six bindings, libpyside6 and package initializer."),
        library("shiboken", "Shiboken6 (selected files)", "6.12.1", "LGPL-3.0-only and embedded third-party terms",
                PYSIDE_SOURCES, QT_COPYRIGHT, "Binding, runtime library and package initializer."),
        library("cpython", "CPython", python_version, "PSF-2.0 and embedded third-party terms",
                python_sources, "Python Software Foundation and contributors",
                "Python.framework, base_library.zip, stdlib in PYZ and CPython extension modules."),
        library("pyinstaller", "PyInstaller bootloader and loader", "6.22.3",
                "GPL-2.0-or-later with the PyInstaller Bootloader Exception",
                "https://github.com/pyinstaller/pyinstaller/tree/v6.22.3",
                "PyInstaller Development Team, Giovanni Bajo, McMillan Enterprises",
                "Bootloader and loader inside Contents/MacOS/StorageCleaner."),
        library("pyinstaller-hooks", "PyInstaller runtime hooks and helpers", "6.22.3", "Apache-2.0",
                "https://github.com/pyinstaller/pyinstaller/tree/v6.22.3",
                "PyInstaller Development Team", "pyi_rth_inspect, pyi_rth_pyside6 and _pyi_rth_utils."),
        library("openssl", "OpenSSL", openssl_version, "Apache-2.0",
                f"https://github.com/openssl/openssl/releases/tag/openssl-{openssl_version}",
                "OpenSSL Project Authors", "libcrypto.3.dylib and libssl.3.dylib from python.org CPython."),
        library("zstd", "Zstandard", zstd_version, "BSD-3-Clause",
                f"https://github.com/facebook/zstd/tree/v{zstd_version}", "Meta Platforms, Inc. and affiliates",
                "libzstd.1.dylib from python.org CPython."),
        library("xz", "XZ Utils / liblzma", "5.2.3", "Public domain (liblzma code)",
                "https://github.com/tukaani-project/xz/tree/v5.2.3",
                "XZ Utils authors", "Static code in CPython _lzma."),
        library("hacl", "HACL*", "8ba599b2f6c9701b3dc961db895b0856a2210f76", "MIT",
                python_sources, "INRIA, CMU, Microsoft Corporation and HACL* Contributors",
                "Static code in CPython _blake2, _md5, _sha1, _sha2 and _sha3."),
        library("mpdec", "libmpdec", "4.0.1", "BSD-2-Clause", python_sources,
                "Stefan Krah", "Static code in CPython _decimal."),
        library("pcre2", "PCRE2", "10.49", "BSD-3-Clause with PCRE2 Binary-Like Packages Exception",
                QT_SOURCES, "University of Cambridge and contributors", "Static code in QtCore."),
        library("freetype", "FreeType", "2.15.0", "FreeType License and bundled file notices",
                QT_SOURCES, "The FreeType Project", "Static code in QtGui, version from QtBase source."),
        library("harfbuzz", "HarfBuzz-NG", "15.1.0", "MIT",
                QT_SOURCES, "HarfBuzz authors, see the QtBase notices", "Static code in QtGui."),
        library("libpng", "libpng", "1.6.59", "Libpng AND libpng-2.0",
                QT_SOURCES, "libpng authors, see the QtBase notices", "Static code in QtGui."),
        library("md4c", "MD4C", "0.6.0", "MIT", QT_SOURCES, "Martin Mitáš",
                "QtGui contains the MD4C diagnostic, version from QtBase source."),
        library("psl", "Public Suffix List", "e452c7058d6946bd76952b128c12f5ce87a5acb8",
                "MPL-2.0", PSL_SOURCE, "Jo Hermans and the Public Suffix List community",
                "Encoded DAFSA present in QtNetwork."),
        library("libpsl", "libpsl (selected lookup code)", "664f3dc85259ec65e30248a61fa1c45b7b0e4c3f",
                "BSD-3-Clause", QT_SOURCES, "See LICENSE.chromium in QtBase and bundled QtBase notices.",
                "Qt-patched DAFSA lookup in QtNetwork; the generator is a build tool."),
    ]
    linked_into = {
        "xz": "cpython", "hacl": "cpython", "mpdec": "cpython",
        "pcre2": "qtbase", "freetype": "qtbase", "harfbuzz": "qtbase",
        "libpng": "qtbase", "md4c": "qtbase", "psl": "qtbase", "libpsl": "qtbase",
    }
    by_ref = {entry["bom-ref"]: entry for entry in libraries}
    for child, parent in linked_into.items():
        by_ref[parent].setdefault("components", []).append(by_ref[child])
    return [entry for entry in libraries if entry["bom-ref"] not in linked_into]


def add_audited_qt_provenance(libraries: list[dict]) -> None:
    by_ref = {entry["bom-ref"]: entry for entry in libraries}
    qt_builds = {
        "qtbase": ("5af1a37e31a869cd6eb8a73d82e2c71a450e6634", "1794833065", "build_1794834832",
                   "65290f9dfa9c6970efb2a47e7ee84d54615d499b"),
        "qtsvg": ("ce2d9787bf7c6e4d9ab79b33b99ebbcfec7aef00", "1794853904", "build_1794854387",
                  "5656724a4de17501735c7385759721435edc57f6"),
        "qttranslations": ("201bdab42f65751f1392b38a5f64ecccc9a0657d", None, None,
                           "405f45361a537c7923c240d51b0ff1c46621c203"),
    }
    for module, (revision, task, run, checksum) in qt_builds.items():
        archive = f"6.12.1-0-202611180803{module}-MacOS-MacOS_26-Clang-MacOS-MacOS_26-X86_64-ARM64.7z"
        component = by_ref[module]
        component["externalReferences"].append({"type": "distribution", "url": QT_INSTALLER + archive})
        evidence = {"installer-spdx-path": f"sbom/{module}-6.12.1.spdx"}
        if task:
            evidence.update({"source-revision": revision, "coin-integration": task,
                             "coin-build-run": run, "installer-spdx-sha1": checksum,
                             "match": "Wheel SPDX ExternalDocumentRef, Mach-O arm64 UUID and all file-backed Mach-O sections"})
        else:
            evidence.update({"matching-source-archive-revision": revision, "installer-qtbase-ru-sha1": checksum})
        component["properties"] = properties("provenance", evidence)

    wheels = {
        "pyside": ("pyside6_essentials", "57145211a3d42fef0e03053e2e95558e9f46e719a7144533b04d50820666c66c"),
        "shiboken": ("shiboken6", "65674daaf4722d392c7d01859bf26a38e878a7a7d9d49ae2a8eba49ff70df084"),
    }
    for component_ref, (package, checksum) in wheels.items():
        component = by_ref[component_ref]
        component["externalReferences"].append({
            "type": "distribution", "url": f"https://pypi.org/project/{package.replace('_', '-')}/6.12.1/",
        })
        component["properties"] = properties("provenance", {
            "wheel": f"{package}-6.12.1-cp310-abi3-macosx_14_0_universal2.whl",
            "wheel-sha256": checksum,
            "candidate-coin-integration": "1795770904",
            "candidate-source-revision": "64a6b68ee0c82fe10e73235113f6362593c33a9a",
            "candidate-coin-build-run": "build_1795770933",
            "source-status": "Ordered wheel entries and build timing match Coin; producer wheel SHA-256 unavailable",
        })

    qtbase = by_ref["qtbase"]
    static_components = {entry["bom-ref"]: entry for entry in qtbase["components"]}
    static_components["freetype"]["description"] = "Bundled in QtGui; version confirmed by Qt Base build SPDX."
    static_components["md4c"]["description"] = "QtGui build SPDX attribution and diagnostic string."
    qtbase["components"].extend([
        library("double-conversion", "Double Conversion", "3.4.0", "BSD-3-Clause",
                QT_SOURCES, "The V8 project authors", "Source code included in QtCore per Qt Base build SPDX."),
        library("libdbus-headers", "libdbus-1 headers", "1.13.12", "AFL-2.1",
                QT_SOURCES, "See the Qt Base notices", "Header-derived code in QtDBus; runtime is resolved dynamically."),
    ])
    by_ref["shiboken"]["properties"].extend(properties("provenance", {
        "numpy-notice": "Missing from the audited PR #8 bundle",
    }))


def inspect_macho(path: Path) -> dict:
    output = subprocess.check_output(["otool", "-l", path], text=True)
    records = re.split(r"^Load command \d+\s*$", output, flags=re.MULTILINE)
    values = {"architecture": subprocess.check_output(["lipo", "-archs", path], text=True).strip()}
    dylibs, rpaths = [], []
    for record in records[1:]:
        command = re.search(r"^\s*cmd (LC_\w+)$", record, re.MULTILINE)
        if command is None:
            continue
        command_name = command[1]
        reference = re.search(r"^\s*(?:name|path) (.+?) \(offset \d+\)$", record, re.MULTILINE)
        if command_name == "LC_ID_DYLIB" and reference:
            values["install-name"] = reference[1]
        elif command_name == "LC_RPATH" and reference:
            rpaths.append(reference[1])
        elif command_name.endswith("_DYLIB") and reference:
            dylibs.append({"command": command_name, "path": reference[1]})
        elif command_name in ("LC_BUILD_VERSION", "LC_VERSION_MIN_MACOSX", "LC_UUID"):
            value = re.search(r"^\s*(minos|version|uuid) (\S+)$", record, re.MULTILINE)
            if value:
                values["uuid" if value[1] == "uuid" else "minimum-macos"] = value[2]
    values.update(dylibs=dylibs, rpaths=rpaths)
    return values


def bundle_entry(app: Path, path: Path, *, raw_symlinks: bool = False) -> dict:
    relative = path.relative_to(app).as_posix()
    component = {"type": "file", "bom-ref": f"file:{relative}", "name": relative}
    if path.is_symlink():
        target = os.readlink(path) if raw_symlinks else path.readlink().as_posix()
        component["properties"] = properties("file", {"symlink-target": target})
        return component
    component["hashes"] = digest(path)
    with path.open("rb") as stream:
        if stream.read(4) in MACHO_MAGIC:
            component["properties"] = properties("macho", inspect_macho(path))
    if relative == "Contents/MacOS/StorageCleaner":
        archive = CArchiveReader(str(path))
        entries = {"carchive": sorted(archive.toc),
                   "pyz": sorted(archive.open_embedded_archive("PYZ.pyz").toc)}
        component["properties"].extend(properties("python", entries))
    elif relative == "Contents/Resources/base_library.zip":
        with ZipFile(path) as archive:
            component["properties"] = properties("python", {"base-library": sorted(archive.namelist())})
    return component


def inventory_sha256(files: list[dict]) -> str:
    inventory = [
        (entry["bom-ref"], "sha256", entry["hashes"][0]["content"]) if "hashes" in entry
        else (entry["bom-ref"], "symlink", entry["properties"][0]["value"])
        for entry in files
    ]
    return hashlib.sha256(json.dumps(inventory, ensure_ascii=True, separators=(",", ":")).encode()).hexdigest()


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate an inventory of a built StorageCleaner bundle.")
    parser.add_argument("app", type=Path)
    parser.add_argument("dmg", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--reference-app", type=Path, help="Compare file hashes and symlink targets with the pre-image app.")
    args = parser.parse_args()
    if args.reference_app is not None:
        try:
            count = verify_matching_inventory(args.reference_app, args.app)
        except ValueError as failure:
            parser.error(str(failure))
        print(f"Mounted app matches pre-image inventory: {count} files and symlinks")
    with (args.app / "Contents/Info.plist").open("rb") as stream:
        info = plistlib.load(stream)
    image = {"type": "file", "bom-ref": "disk-image", "name": args.dmg.name,
             "hashes": digest(args.dmg)}
    audited = image["hashes"][0]["content"] == AUDITED_DMG
    files = [
        bundle_entry(args.app, path, raw_symlinks=not audited)
        for path in sorted(args.app.rglob("*"))
        if path.is_symlink() or path.is_file()
    ]
    if audited and inventory_sha256(files) != AUDITED_BUNDLE_INVENTORY:
        parser.error("The application inventory does not match the audited DMG.")
    if not audited:
        resources = args.app / "Contents/Resources/Licenses"
        for filename in (f"CPython-{CPYTHON_VERSION}.txt", f"OpenSSL-{OPENSSL_VERSION}.txt",
                         f"Zstandard-{ZSTD_VERSION}.txt"):
            if not (resources / filename).is_file():
                parser.error(f"Bundle lacks the current runtime license resource: {filename}. "
                             "Use the matching historical revision for older bundles.")
    libraries = bundled_libraries(historical=audited)
    shiboken = next((entry for entry in files if entry["name"] == AUDITED_SHIBOKEN_PATH), None)
    if shiboken and shiboken.get("hashes") == [{"alg": "SHA-256", "content": AUDITED_SHIBOKEN_SHA256}]:
        numpy = library("numpy-c-api", "NumPy C API header-derived code", "2.4.6", "BSD-3-Clause",
                        "https://pypi.org/project/numpy/2.4.6/#files", "NumPy Developers",
                        "Compiled C API importer in libshiboken6.")
        numpy["licenses"] = [{"license": {"id": "BSD-3-Clause",
                                         "url": "https://github.com/numpy/numpy/blob/v2.4.6/LICENSE.txt"}}]
        next(entry for entry in libraries if entry["bom-ref"] == "shiboken")["components"] = [numpy]
    if audited:
        add_audited_qt_provenance(libraries)
    version = info["CFBundleShortVersionString"]
    root = {
        "type": "application", "bom-ref": "storagecleaner", "name": "StorageCleaner",
        "version": version, "licenses": [{"license": {"id": "MIT"}}],
        "copyright": "2026 Alexander Shevtsov",
        "externalReferences": [{"type": "vcs", "url": PROJECT_URL}],
        "properties": properties("bundle", {
            "platform": "macOS arm64", "minimum-macos": info["LSMinimumSystemVersion"],
            "scope": "Physical bundle files and symlinks, PyInstaller archive members and identified "
                     "libraries. Static attribution is incomplete; see DISTRIBUTION_COMPLIANCE.md.",
        }),
        "components": [image, *libraries, *files],
    }
    document = {
        "$schema": "http://cyclonedx.org/schema/bom-1.6.schema.json",
        "bomFormat": "CycloneDX",
        "specVersion": "1.6",
        "version": 3 if audited else 1,
        "metadata": {"component": root, "lifecycles": [{"phase": "post-build"}]},
        "compositions": [{"aggregate": "incomplete_third_party_only", "assemblies": ["storagecleaner"]}],
    }
    args.output.write_text(json.dumps(document, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
