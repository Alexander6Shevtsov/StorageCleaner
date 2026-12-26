import argparse
import hashlib
import json
import os
import plistlib
import re
import subprocess
from pathlib import Path
from zipfile import ZipFile

from verify_bundle import (MACHO_MAGIC, USER_RELINK_IDENTIFIER, USER_RELINK_PROVENANCE,
                           reject_user_profile, verify_expat_notice, verify_matching_inventory)
from verify_runtime import EXPECTED_RUNTIME


QT_VERSION = "6.12.1"
PYINSTALLER_VERSION = "6.22.3"
LOCKED_WHEEL_SHA256 = {
    "pyside6-essentials": "57145211a3d42fef0e03053e2e95558e9f46e719a7144533b04d50820666c66c",
    "shiboken6": "65674daaf4722d392c7d01859bf26a38e878a7a7d9d49ae2a8eba49ff70df084",
    "pyinstaller": "052f4a1cd4f81092ccb7a18fe8ebc9ecf832a5917317e39fb3775af4e959b253",
}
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
AUDITED_EVIDENCE = Path(__file__).with_name("sbom-audited-evidence.json")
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
                "PyInstaller Development Team",
                "pyi_rth_inspect, pyi_rth_pyside6 and _pyi_rth_utils." if historical else
                "pyi_rth_inspect, pyi_rth_pkgutil, pyi_rth_pyside6 and _pyi_rth_utils."),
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


def load_audited_evidence() -> dict:
    try:
        manifest = json.loads(AUDITED_EVIDENCE.read_text(encoding="utf-8"))
        groups = manifest["groups"]
        expected = {name: QT_VERSION for name in ("qtbase", "qtsvg", "qttranslations", "pyside", "shiboken")}
        expected["cpython"] = CPYTHON_VERSION
        if set(groups) != set(expected):
            raise ValueError("unexpected evidence group set")
        for name, version in expected.items():
            evidence = groups[name]
            records = evidence["files"]
            paths = [record["path"] for record in records]
            if evidence["version"] != version or not records or len(paths) != len(set(paths)):
                raise ValueError(f"missing, duplicate or wrong-version records for {name}")
            if any(not re.fullmatch(r"[0-9a-f]{64}", record["sha256"])
                   or ("version-context" in record and record["version-context"] not in paths)
                   for record in records):
                raise ValueError(f"invalid digest or version context for {name}")
    except (OSError, ValueError, TypeError, KeyError) as failure:
        raise ValueError(f"Invalid or missing audited evidence manifest {AUDITED_EVIDENCE.name}: {failure}") from failure
    return manifest


def validate_release_configuration() -> None:
    """Fail closed if the release lock changes without reviewing SBOM claims."""
    load_audited_evidence()
    config = Path(__file__).resolve().parent
    root = config.parents[1]
    expected_pins = {"pyside6-essentials": QT_VERSION, "shiboken6": QT_VERSION,
                     "pyinstaller": PYINSTALLER_VERSION}
    for lock in (config / "requirements.txt", root / "requirements-qt.txt"):
        observed = {}
        continuation = None
        for raw in lock.read_text(encoding="utf-8").splitlines():
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            if continuation:
                pinned = re.fullmatch(r"--hash=sha256:([0-9a-f]{64})", line)
                if pinned is None:
                    raise ValueError(f"Invalid wheel SHA-256 lock line in {lock.name}")
                expected_hash = LOCKED_WHEEL_SHA256.get(continuation)
                if expected_hash is not None and pinned[1] != expected_hash:
                    raise ValueError(f"Review SBOM attribution for {continuation}: unexpected wheel SHA-256")
                continuation = None
                continue
            match = re.fullmatch(r"([A-Za-z0-9_.-]+)==([^\s;]+?)(?:\s+(\\))?", line)
            if not match or bool(match[3]) != (lock.name == "requirements.txt"):
                raise ValueError(f"Invalid dependency lock line in {lock.name}")
            observed.setdefault(match[1].lower(), []).append(match[2])
            continuation = match[1].lower() if match[3] else None
        if continuation:
            raise ValueError(f"Missing wheel SHA-256 lock line in {lock.name}")
        for package, version in expected_pins.items():
            if package == "pyinstaller" and lock.name == "requirements-qt.txt":
                continue
            if observed.get(package) != [version]:
                raise ValueError(f"Review SBOM attribution for {package}: unexpected pin in {lock.name}")
    expected_runtime = {"qt": QT_VERSION, "pyside": QT_VERSION, "shiboken": QT_VERSION,
                        "cpython": CPYTHON_VERSION, "openssl": OPENSSL_VERSION, "zstd": ZSTD_VERSION}
    if any(EXPECTED_RUNTIME.get(name) != version for name, version in expected_runtime.items()):
        raise ValueError("Review SBOM attribution for updated runtime declarations")
    if (root / ".python-version").read_text(encoding="utf-8").strip() != CPYTHON_VERSION:
        raise ValueError("Review SBOM attribution for updated CPython pin")


def validate_bundle_release_context(app: Path, *, historical: bool = False) -> None:
    """Verify shipped version context before assigning the locked versions in the CLI."""
    reject_user_profile(app)
    frameworks = app / "Contents/Frameworks"
    qt = frameworks / "PySide6/Qt/lib"
    expected_frameworks = {f"Qt{name}.framework" for name in ("Core", "DBus", "Gui", "Network", "Svg", "Widgets")}
    if {path.name for path in qt.glob("Qt*.framework")} != expected_frameworks:
        raise ValueError("Unexpected or missing Qt frameworks; review SBOM attribution")
    for name in expected_frameworks:
        path = qt / name / "Versions/A/Resources/Info.plist"
        with path.open("rb") as stream:
            info = plistlib.load(stream)
        if info.get("CFBundleVersion") != QT_VERSION:
            raise ValueError(f"{name}: unsupported Qt version context; review SBOM attribution")
    python_info = frameworks / "Python.framework/Versions/3.14/Resources/Info.plist"
    with python_info.open("rb") as stream:
        info = plistlib.load(stream)
    expected_python = "3.14.10" if historical else CPYTHON_VERSION
    if info.get("CFBundleVersion") != expected_python:
        raise ValueError("Unsupported Python framework version context; review SBOM attribution")
    licenses = app / "Contents/Resources/Licenses"
    for package in ("pyside6-essentials", "shiboken6"):
        expected = f"{package}-{QT_VERSION}.spdx"
        if {path.name for path in licenses.glob(f"{package}-*.spdx")} != {expected}:
            raise ValueError(f"Unexpected or missing supplier SPDX for {package}; review SBOM attribution")
        # Supplier documents may contain many package sections; check the version
        # associated with the supplier package itself, not unrelated tool versions.
        text = (licenses / expected).read_text(encoding="utf-8")
        sections = re.split(r"^PackageName: ", text, flags=re.MULTILINE)[1:]
        supplier = [section for section in sections if section.splitlines()[0] == package]
        versions = [line.removeprefix("PackageVersion: ") for section in supplier
                    for line in section.splitlines() if line.startswith("PackageVersion: ")]
        if len(supplier) != 1 or versions != [QT_VERSION]:
            raise ValueError(f"{package}: unsupported supplier SPDX version; review SBOM attribution")


def audited_file_matches(entry: dict, expected: dict) -> bool:
    path = expected["path"]
    if (entry.get("type") != "file" or entry.get("name") != path
            or entry.get("bom-ref") != f"file:{path}"
            or entry.get("hashes") != [{"alg": "SHA-256", "content": expected["sha256"]}]):
        return False
    observed = entry.get("properties", [])
    for name in ("architecture", "uuid", "minimum-macos", "install-name"):
        key = f"storagecleaner:macho:{name}"
        values = [item["value"] for item in observed if item["name"] == key]
        if values != ([expected[name]] if name in expected else []):
            return False
    return True


def qt_native_group(entry: dict) -> str | None:
    if not any(item["name"] == "storagecleaner:macho:architecture"
               for item in entry.get("properties", [])):
        return None
    path = entry["name"]
    if path.startswith("Contents/Frameworks/PySide6/Qt/"):
        return "qtsvg" if "/QtSvg.framework/" in path else "qtbase"
    if path.startswith("Contents/Frameworks/PySide6/"):
        return "pyside"
    if path.startswith("Contents/Frameworks/shiboken6/"):
        return "shiboken"
    return None


def match_audited_evidence(libraries: list[dict], files: list[dict]) -> tuple[dict, dict]:
    manifest = load_audited_evidence()
    by_ref = {entry["bom-ref"]: entry for entry in libraries}
    by_path = {}
    for entry in files:
        by_path.setdefault(entry["name"], []).append(entry)
    matched, complete = {}, {}
    for group, evidence in manifest["groups"].items():
        records = evidence["files"]
        observed = set()
        if by_ref[group]["version"] == evidence["version"]:
            for expected in records:
                path = expected["path"]
                candidates = by_path.get(path, [])
                if len(candidates) == 1 and audited_file_matches(candidates[0], expected):
                    observed.add(path)
        # Exact framework version metadata and supplier SPDX are independent
        # context checks in addition to the native SHA-256 and declared version.
        for expected in records:
            context = expected.get("version-context")
            if context is not None and context not in observed:
                observed.discard(expected["path"])
        # One incorrect or unexpected native component invalidates whole-group evidence,
        # without invalidating observations about other independently matched files.
        expected_native = {record["path"] for record in records if "architecture" in record}
        actual_native = {entry["name"] for entry in files if qt_native_group(entry) == group}
        matched[group] = observed
        complete[group] = (len(observed) == len(records)
                           and (group == "cpython" or expected_native == actual_native))
    return matched, complete


def add_audited_qt_provenance(libraries: list[dict], files: list[dict]) -> None:
    by_ref = {entry["bom-ref"]: entry for entry in libraries}
    matched, complete = match_audited_evidence(libraries, files)
    qt_builds = {
        "qtbase": ("5af1a37e31a869cd6eb8a73d82e2c71a450e6634", "1794833065", "build_1794834832",
                   "65290f9dfa9c6970efb2a47e7ee84d54615d499b"),
        "qtsvg": ("ce2d9787bf7c6e4d9ab79b33b99ebbcfec7aef00", "1794853904", "build_1794854387",
                  "5656724a4de17501735c7385759721435edc57f6"),
        "qttranslations": ("201bdab42f65751f1392b38a5f64ecccc9a0657d", None, None,
                           "405f45361a537c7923c240d51b0ff1c46621c203"),
    }
    for module, (revision, task, run, checksum) in qt_builds.items():
        if not complete[module]:
            continue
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
        "pyside": ("pyside6_essentials", LOCKED_WHEEL_SHA256["pyside6-essentials"]),
        "shiboken": ("shiboken6", LOCKED_WHEEL_SHA256["shiboken6"]),
    }
    for component_ref, (package, checksum) in wheels.items():
        if not complete[component_ref]:
            continue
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

    for group in ("qtbase", "qtsvg", "qttranslations", "pyside", "shiboken"):
        component = by_ref[group]
        component.setdefault("properties", []).extend(properties("attribution", {
            "group-evidence": "VERIFIED exact audited inventory scope" if complete[group]
                              else "UNRESOLVED complete group identity",
            "matched-files": sorted(matched[group]),
            "scope": "Per-file SHA-256, path, ARM64 UUID, architecture, minimum macOS and "
                     "install name when present, declared version and audited version-context "
                     "file hashes where applicable. This is not "
                     "proof of full Corresponding Source or producer wheel output identity.",
        }))

    qtbase = by_ref["qtbase"]
    qtcore = "Contents/Frameworks/PySide6/Qt/lib/QtCore.framework/Versions/A/QtCore"
    qtdbus = "Contents/Frameworks/PySide6/Qt/lib/QtDBus.framework/Versions/A/QtDBus"
    qtgui = "Contents/Frameworks/PySide6/Qt/lib/QtGui.framework/Versions/A/QtGui"
    qtnetwork = "Contents/Frameworks/PySide6/Qt/lib/QtNetwork.framework/Versions/A/QtNetwork"
    qt_candidates = (
        ("pcre2", qtcore, "static-code"), ("freetype", qtgui, "static-code"),
        ("harfbuzz", qtgui, "static-code"), ("libpng", qtgui, "static-code"),
        ("md4c", qtgui, "static-code"), ("psl", qtnetwork, "embedded-data"),
        ("libpsl", qtnetwork, "static-code"),
    )
    static_components = {entry["bom-ref"]: entry for entry in qtbase.pop("components", [])}
    for ref, path, kind in qt_candidates:
        if path in matched["qtbase"]:
            basis = {
                "pcre2": "PCRE2 version string and historical build SPDX",
                "freetype": "Defined FT_Init_FreeType and historical build SPDX",
                "harfbuzz": "HarfBuzz version marker and historical build SPDX",
                "libpng": "libpng version marker and historical build SPDX",
                "md4c": "MD4C diagnostic and historical build SPDX",
                "psl": "Historical reconstructed DAFSA payload matched within QtNetwork",
                "libpsl": "Historical Qt-patched DAFSA lookup attribution and defined qIsEffectiveTLD",
            }[ref]
            status = "VERIFIED" if kind == "embedded-data" else "PARTIALLY VERIFIED"
            append_attribution(qtbase, static_components[ref], path, kind, status,
                               "VERIFIED identical audited carrier; " + basis + (
                                   "; exact retained static members unresolved" if kind == "static-code" else ""
                               ))
    if qtcore in matched["qtbase"]:
        append_attribution(qtbase,
            library("double-conversion", "Double Conversion", "3.4.0", "BSD-3-Clause",
                    QT_SOURCES, "The V8 project authors",
                    "Qt Base build SPDX and Coin link command identify eight input objects; "
                    "exact retained members not established."),
            qtcore, "static-link-input", "PARTIALLY VERIFIED",
            "QtBase Coin build_1794834832 lines 995–996 and 3108; exact carrier SHA-256")
    if qtdbus in matched["qtbase"]:
        dbus = library("libdbus-headers", "libdbus-1 headers", "1.13.12",
                       "AFL-2.1 OR GPL-2.0-or-later", QT_SOURCES, "CodeFactory AB, Red Hat, Inc.",
                       "Vendored headers used by QtDBus; no separate shipped libdbus runtime.")
        dbus["licenses"] = [{"expression": "AFL-2.1 OR GPL-2.0-or-later"}]
        append_attribution(qtbase, dbus, qtdbus, "header-derived", "PARTIALLY VERIFIED",
                           "QtBase SPDX and aggregate notices; exact carrier; retained code not fully mapped")
        qtbase.setdefault("properties", []).extend(properties("dependency", {
            "dbus-runtime": "Dynamic resolution mechanism observed; runtime libdbus is external "
                            "if available, not shipped or a direct LC_LOAD dependency. Runtime load untested."
        }))

    shiboken_path = "Contents/Frameworks/shiboken6/libshiboken6.abi3.6.12.dylib"
    if shiboken_path in matched["shiboken"]:
        numpy = library("numpy-c-api", "NumPy C API header-derived code", "2.4.6", "BSD-3-Clause",
                        "https://pypi.org/project/numpy/2.4.6/#files", "NumPy Developers",
                        "Compiled C API importer in libshiboken6; not a separate NumPy runtime.")
        numpy["licenses"] = [{"license": {"id": "BSD-3-Clause",
                                         "url": "https://github.com/numpy/numpy/blob/v2.4.6/LICENSE.txt"}}]
        append_attribution(by_ref["shiboken"], numpy, shiboken_path, "header-derived", "VERIFIED",
                           "Matched carrier, initNumPyArrayConverters and _ARRAY_API diagnostic")
    binding_path = "Contents/Frameworks/PySide6/QtCore.abi3.so"
    if binding_path in matched["pyside"]:
        by_ref["pyside"].setdefault("properties", []).extend(properties("attribution", {
            "qt-owned-static-carrier": binding_path,
            "qt-owned-darwin-permission-handlers": ["Bluetooth", "Calendar", "Camera", "Contacts", "Microphone"],
            "qt-owned-static-evidence": "VERIFIED: defined text symbols and ObjC class metadata; "
                                        "exact archive member counts unresolved; no runtime permission request inferred.",
        }))

    for ref, binary, name, version, license_name, source, copyright_text, details in (
        ("sqlite", "_sqlite3.cpython-314-darwin.so", "SQLite", "3.50.4", "Public domain",
         "https://sqlite.org/src/info/4d8adfb30e03f9cf27f800a2c1ba3c48fb4ca1b08b0f5ed59a4d5ecbf45e20a3",
         "SQLite authors; public domain", "Defined sqlite3_libversion/sourceid/open_v2 and version/source ID."),
        ("expat", "pyexpat.cpython-314-darwin.so", "Expat", "2.11.0", "MIT",
         "https://github.com/python/cpython/tree/v3.14.11/Modules/expat",
         "Thai Open Source Software Center Ltd, Clark Cooper and Expat maintainers",
         "Defined _PyExpat_XML_ParserCreate_MM and expat_2.11.0 version marker."),
    ):
        carrier = f"Contents/Frameworks/python3__dot__14/lib-dynload/{binary}"
        if carrier in matched["cpython"]:
            append_attribution(by_ref["cpython"],
                library(ref, name, version, license_name, source, copyright_text, details),
                carrier, "static-code", "VERIFIED", "2026-12-25 physical audit and exact carrier hash")


def append_attribution(parent: dict, component: dict, carrier: str, kind: str,
                       status: str, evidence: str) -> None:
    component["properties"] = properties("attribution", {
        "carrier": carrier, "kind": kind, "status": status, "evidence": evidence,
    })
    parent.setdefault("components", []).append(component)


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
        from PyInstaller.archive.readers import CArchiveReader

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
    try:
        validate_release_configuration()
    except (OSError, ValueError) as failure:
        parser.error(str(failure))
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
    try:
        validate_bundle_release_context(args.app, historical=audited)
        if not audited:
            verify_expat_notice(args.app / "Contents/Resources")
    except (OSError, ValueError) as failure:
        parser.error(str(failure))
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
    document = build_document(info, image, files, historical=audited)
    args.output.write_text(json.dumps(document, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def build_document(info: dict, image: dict, files: list[dict], *, historical: bool = False) -> dict:
    if (info.get("CFBundleIdentifier") == USER_RELINK_IDENTIFIER
            or any(entry.get("name") == f"Contents/Resources/{USER_RELINK_PROVENANCE}" for entry in files)):
        raise ValueError("User-relink inventory is not eligible for official provenance")
    libraries = bundled_libraries(historical=historical)
    add_audited_qt_provenance(libraries, files)
    by_ref = {entry["bom-ref"]: entry for entry in libraries}
    for ref in ("qtbase", "qtsvg", "pyside", "shiboken", "cpython", "openssl", "zstd"):
        by_ref[ref].setdefault("properties", []).extend(properties("distribution", {
            "kind": "dynamic-native-and-python-runtime" if ref in ("pyside", "shiboken", "cpython")
                    else "dynamic-native",
            "version-basis": "Declared release configuration; individual evidence recorded when matched",
        }))
    by_ref["qttranslations"]["properties"].extend(properties("distribution", {"kind": "data"}))
    for component in by_ref["cpython"].get("components", []):
        if component["bom-ref"] in ("xz", "hacl", "mpdec"):
            component["properties"] = properties("attribution", {
                "kind": "static-code", "status": "REPORTED", "evidence": "Runtime configuration "
                "and prior symbol checks; exact current retained objects not asserted by this record",
            })
    system = sorted({dependency["path"] for entry in files for item in entry.get("properties", [])
                     if item["name"] == "storagecleaner:macho:dylibs"
                     for dependency in json.loads(item["value"])
                     if dependency["path"].startswith(("/usr/lib/", "/System/Library/"))})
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
            "system-libraries": system,
            "system-libraries-scope": "Direct system load commands; external macOS code, not shipped.",
            "build-only": "Qt lrelease, Shiboken generator, libclang/LLVM and packaging tools; "
                          "not runtime library records. Wheel SPDX describes a wider supplier scope.",
            "dependency-graph": "Raw per-file load commands; full resolved transitive graph not established.",
        }),
        "components": [image, *libraries, *files],
    }
    document = {
        "$schema": "http://cyclonedx.org/schema/bom-1.6.schema.json",
        "bomFormat": "CycloneDX",
        "specVersion": "1.6",
        "version": 4 if historical else 2,
        "metadata": {"component": root, "lifecycles": [{"phase": "post-build"}]},
        "compositions": [{"aggregate": "incomplete_third_party_only", "assemblies": ["storagecleaner"]}],
    }
    return document


if __name__ == "__main__":
    main()
