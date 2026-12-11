import argparse
import hashlib
import json
import plistlib
import re
import subprocess
from pathlib import Path
from zipfile import ZipFile

from PyInstaller.archive.readers import CArchiveReader

from verify_bundle import MACHO_MAGIC


QT_SOURCES = "https://download.qt.io/official_releases/qt/6.12/6.12.1/submodules/"
PYSIDE_SOURCES = (
    "https://download.qt.io/official_releases/QtForPython/pyside6/PySide6-6.12.1-src/"
)
CPYTHON_SOURCES = "https://www.python.org/ftp/python/3.14.10/Python-3.14.10.tar.xz"
PSL_SOURCE = ("https://raw.githubusercontent.com/publicsuffix/list/"
              "e452c7058d6946bd76952b128c12f5ce87a5acb8/public_suffix_list.dat")
QT_COPYRIGHT = "The Qt Company Ltd. and contributors"
PROJECT_URL = "https://github.com/Alexander6Shevtsov/StorageCleaner"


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


def bundled_libraries() -> list[dict]:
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
        library("cpython", "CPython", "3.14.10", "PSF-2.0 and embedded third-party terms",
                CPYTHON_SOURCES, "Python Software Foundation and contributors",
                "Python.framework, base_library.zip, stdlib in PYZ and CPython extension modules."),
        library("pyinstaller", "PyInstaller bootloader and loader", "6.22.3",
                "GPL-2.0-or-later with the PyInstaller Bootloader Exception",
                "https://github.com/pyinstaller/pyinstaller/tree/v6.22.3",
                "PyInstaller Development Team, Giovanni Bajo, McMillan Enterprises",
                "Bootloader and loader inside Contents/MacOS/StorageCleaner."),
        library("pyinstaller-hooks", "PyInstaller runtime hooks and helpers", "6.22.3", "Apache-2.0",
                "https://github.com/pyinstaller/pyinstaller/tree/v6.22.3",
                "PyInstaller Development Team", "pyi_rth_inspect, pyi_rth_pyside6 and _pyi_rth_utils."),
        library("openssl", "OpenSSL", "3.5.9", "Apache-2.0",
                "https://github.com/openssl/openssl/releases/tag/openssl-3.5.9",
                "OpenSSL Project Authors", "libcrypto.3.dylib and libssl.3.dylib from python.org CPython."),
        library("zstd", "Zstandard", "1.5.7", "BSD-3-Clause",
                "https://github.com/facebook/zstd/tree/v1.5.7", "Meta Platforms, Inc. and affiliates",
                "libzstd.1.dylib from python.org CPython."),
        library("xz", "XZ Utils / liblzma", "5.2.3", "Public domain (liblzma code)",
                "https://github.com/tukaani-project/xz/tree/v5.2.3",
                "XZ Utils authors", "Static code in CPython _lzma."),
        library("hacl", "HACL*", "8ba599b2f6c9701b3dc961db895b0856a2210f76", "MIT",
                CPYTHON_SOURCES, "INRIA, CMU, Microsoft Corporation and HACL* Contributors",
                "Static code in CPython _blake2, _md5, _sha1, _sha2 and _sha3."),
        library("mpdec", "libmpdec", "4.0.1", "BSD-2-Clause", CPYTHON_SOURCES,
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


def bundle_entry(app: Path, path: Path) -> dict:
    relative = path.relative_to(app).as_posix()
    component = {"type": "file", "bom-ref": f"file:{relative}", "name": relative}
    if path.is_symlink():
        component["properties"] = properties("file", {"symlink-target": path.readlink().as_posix()})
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


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate an inventory of a built StorageCleaner bundle.")
    parser.add_argument("app", type=Path)
    parser.add_argument("dmg", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    with (args.app / "Contents/Info.plist").open("rb") as stream:
        info = plistlib.load(stream)
    files = [
        bundle_entry(args.app, path) for path in sorted(args.app.rglob("*"))
        if path.is_symlink() or path.is_file()
    ]
    image = {"type": "file", "bom-ref": "disk-image", "name": args.dmg.name,
             "hashes": digest(args.dmg)}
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
        "components": [image, *bundled_libraries(), *files],
    }
    document = {
        "$schema": "http://cyclonedx.org/schema/bom-1.6.schema.json",
        "bomFormat": "CycloneDX",
        "specVersion": "1.6",
        "version": 1,
        "metadata": {"component": root, "lifecycles": [{"phase": "post-build"}]},
        "compositions": [{"aggregate": "incomplete_third_party_only", "assemblies": ["storagecleaner"]}],
    }
    args.output.write_text(json.dumps(document, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
