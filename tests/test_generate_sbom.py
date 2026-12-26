import copy
import importlib.util
import json
import plistlib
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch



MODULE_DIR = Path(__file__).resolve().parents[1] / "packaging/macos"
sys.path.insert(0, str(MODULE_DIR))
try:
    SPEC = importlib.util.spec_from_file_location("storagecleaner_generate_sbom", MODULE_DIR / "generate_sbom.py")
    SBOM = importlib.util.module_from_spec(SPEC)
    SPEC.loader.exec_module(SBOM)
finally:
    sys.path.remove(str(MODULE_DIR))


class EvidenceTransferTests(unittest.TestCase):
    def setUp(self):
        manifest = json.loads(SBOM.AUDITED_EVIDENCE.read_text())
        self.entries = {}
        for group, evidence in manifest["groups"].items():
            for record in evidence["files"]:
                path = record["path"]
                self.entries[path] = {
                    "type": "file", "name": path, "bom-ref": f"file:{path}",
                    "hashes": [{"alg": "SHA-256", "content": record["sha256"]}],
                    "properties": SBOM.properties("macho", {
                        key: record[key] for key in ("architecture", "uuid", "minimum-macos", "install-name")
                        if key in record
                    }),
                }
        self.core = "Contents/Frameworks/PySide6/Qt/lib/QtCore.framework/Versions/A/QtCore"
        self.binding = "Contents/Frameworks/PySide6/QtCore.abi3.so"
        self.shiboken = "Contents/Frameworks/shiboken6/libshiboken6.abi3.6.12.dylib"

    def components(self, *, files=None, image_hash="1" * 64):
        if files is None:
            files = list(self.entries.values())
        document = SBOM.build_document(
            {"CFBundleShortVersionString": "1.1.0", "LSMinimumSystemVersion": "26.0"},
            {"type": "file", "bom-ref": "disk-image", "name": "new-dmg",
             "hashes": [{"alg": "SHA-256", "content": image_hash}]},
            files,
        )
        self.assertEqual(document["compositions"][0]["aggregate"], "incomplete_third_party_only")
        return {component["bom-ref"]: component for component in document["metadata"]["component"]["components"]}

    def property(self, component, name):
        return next((entry["value"] for entry in component.get("properties", [])
                     if entry["name"] == name), None)

    def children(self, component):
        return {entry["bom-ref"]: entry for entry in component.get("components", [])}

    def test_exact_matching_five_groups_independent_of_dmg_hash(self):
        first = self.components()
        second = self.components(image_hash="2" * 64)
        for group in ("qtbase", "qtsvg", "qttranslations", "pyside", "shiboken"):
            self.assertEqual(first[group], second[group])
            self.assertIn("VERIFIED", self.property(first[group], "storagecleaner:attribution:group-evidence"))
            self.assertTrue(any("storagecleaner:provenance:" in p["name"] for p in first[group]["properties"]))
        static = self.children(first["qtbase"])
        for ref in ("pcre2", "freetype", "harfbuzz", "libpng", "md4c", "libpsl"):
            self.assertEqual(self.property(static[ref], "storagecleaner:attribution:status"), "PARTIALLY VERIFIED")
        self.assertEqual(self.property(static["psl"], "storagecleaner:attribution:status"), "VERIFIED")
        self.assertIn("pyi_rth_pkgutil", first["pyinstaller-hooks"]["description"])
        self.assertIn("double-conversion", static)
        self.assertIn("libdbus-headers", self.children(first["qtbase"]))
        self.assertIn("sqlite", self.children(first["cpython"]))
        self.assertIn("expat", self.children(first["cpython"]))
        self.assertIn("numpy-c-api", self.children(first["shiboken"]))
        self.assertEqual(len(json.loads(self.property(first["pyside"],
                         "storagecleaner:attribution:qt-owned-darwin-permission-handlers"))), 5)
        self.assertFalse(any("permission" in name for name in self.children(first["pyside"])))

    def test_changed_binary_does_not_transfer_group_or_carrier_evidence(self):
        self.entries[self.core]["hashes"][0]["content"] = "0" * 64
        result = self.components()
        self.assertIn("UNRESOLVED", self.property(result["qtbase"], "storagecleaner:attribution:group-evidence"))
        self.assertIsNone(self.property(result["qtbase"], "storagecleaner:provenance:source-revision"))
        self.assertNotIn("double-conversion", self.children(result["qtbase"]))
        self.assertNotIn("pcre2", self.children(result["qtbase"]))
        self.assertIn("libdbus-headers", self.children(result["qtbase"]))
        self.assertTrue(self.property(result["qtsvg"], "storagecleaner:provenance:source-revision"))

    def test_same_hash_wrong_uuid_architecture_version_or_install_name_is_rejected(self):
        for key in ("uuid", "architecture", "minimum-macos", "install-name"):
            with self.subTest(key=key):
                entries = copy.deepcopy(self.entries)
                for prop in entries[self.core]["properties"]:
                    if prop["name"] == f"storagecleaner:macho:{key}":
                        prop["value"] = "wrong"
                result = self.components(files=list(entries.values()))
                self.assertNotIn("double-conversion", self.children(result["qtbase"]))
        libraries = SBOM.bundled_libraries()
        next(entry for entry in libraries if entry["bom-ref"] == "qtbase")["version"] = "6.12.2"
        SBOM.add_audited_qt_provenance(libraries, list(self.entries.values()))
        base = next(entry for entry in libraries if entry["bom-ref"] == "qtbase")
        self.assertNotIn("double-conversion", self.children(base))
        self.assertIsNone(self.property(base, "storagecleaner:provenance:source-revision"))

    def test_symlink_or_wrong_component_context_is_rejected(self):
        for field, value in (("type", "library"), ("bom-ref", "file:unrelated"), ("name", "elsewhere")):
            with self.subTest(field=field):
                entries = copy.deepcopy(self.entries)
                entries[self.binding][field] = value
                result = self.components(files=list(entries.values()))
                self.assertIsNone(self.property(result["pyside"], "storagecleaner:attribution:qt-owned-static-carrier"))

    def test_missing_and_duplicate_records_cannot_transfer(self):
        files = [entry for path, entry in self.entries.items() if path != self.shiboken]
        self.assertNotIn("numpy-c-api", self.children(self.components(files=files)["shiboken"]))
        files = list(self.entries.values()) + [self.entries[self.shiboken]]
        self.assertNotIn("numpy-c-api", self.children(self.components(files=files)["shiboken"]))

    def test_unexpected_native_suppresses_group_not_independent_attribution(self):
        extra = copy.deepcopy(self.entries[self.core])
        extra["name"] = "Contents/Frameworks/PySide6/Qt/lib/QtUnexpected"
        extra["bom-ref"] = "file:" + extra["name"]
        result = self.components(files=list(self.entries.values()) + [extra])
        self.assertIsNone(self.property(result["qtbase"], "storagecleaner:provenance:source-revision"))
        self.assertIn("double-conversion", self.children(result["qtbase"]))

    def test_non_native_translation_and_spdx_hashes_are_checked(self):
        for suffix, group in (("qtbase_ru.qm", "qttranslations"), ("pyside6-essentials-6.12.1.spdx", "pyside")):
            with self.subTest(group=group):
                entries = copy.deepcopy(self.entries)
                path = next(path for path in entries if path.endswith(suffix))
                entries[path]["hashes"][0]["content"] = "0" * 64
                result = self.components(files=list(entries.values()))
                self.assertIn("UNRESOLVED", self.property(result[group], "storagecleaner:attribution:group-evidence"))
                self.assertFalse(any("storagecleaner:provenance:" in p["name"] for p in result[group]["properties"]))

    def test_changed_framework_version_context_suppresses_carrier_attribution(self):
        info = self.core.rsplit("/", 1)[0] + "/Resources/Info.plist"
        self.entries[info]["hashes"][0]["content"] = "0" * 64
        result = self.components()["qtbase"]
        self.assertNotIn("double-conversion", self.children(result))
        self.assertIn("UNRESOLVED", self.property(result, "storagecleaner:attribution:group-evidence"))

    def test_new_expat_notice_matches_audited_upstream(self):
        notice = MODULE_DIR / "licenses/Expat-2.11.0.txt"
        self.assertEqual(SBOM.digest(notice)[0]["content"],
                         "31b15de82aa19a845156169a17a5488bf597e561b2c318d159ed583139b25e87")
        self.assertIn("2001-2025 Expat maintainers", notice.read_text())

    def test_changed_runtime_carriers_never_receive_new_static_claim(self):
        for suffix, child in (("_sqlite3.cpython-314-darwin.so", "sqlite"),
                              ("pyexpat.cpython-314-darwin.so", "expat")):
            with self.subTest(child=child):
                entries = copy.deepcopy(self.entries)
                path = next(path for path in entries if path.endswith(suffix))
                entries[path]["hashes"][0]["content"] = "0" * 64
                result = self.components(files=list(entries.values()))
                self.assertNotIn(child, self.children(result["cpython"]))


class ReleaseContextTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.app = self.root / "StorageCleaner.app"
        self.frameworks = self.app / "Contents/Frameworks"
        self.qt = self.frameworks / "PySide6/Qt/lib"
        self.licenses = self.app / "Contents/Resources/Licenses"
        self.licenses.mkdir(parents=True)
        for name in ("Core", "DBus", "Gui", "Network", "Svg", "Widgets"):
            self.write_plist(self.qt / f"Qt{name}.framework/Versions/A/Resources/Info.plist", "6.12.1")
        self.write_plist(self.frameworks / "Python.framework/Versions/3.14/Resources/Info.plist", "3.14.11")
        for package in ("pyside6-essentials", "shiboken6"):
            (self.licenses / f"{package}-6.12.1.spdx").write_text(
                f"PackageName: {package}\nSPDXID: SPDXRef-Package\nPackageVersion: 6.12.1\n"
                "PackageName: CPython\nPackageVersion: 3.13.7\n", encoding="utf-8")

    def write_plist(self, path, version):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(plistlib.dumps({"CFBundleVersion": version}))

    def test_exact_release_context_and_unsupported_qt_version(self):
        SBOM.validate_bundle_release_context(self.app)
        self.write_plist(self.qt / "QtCore.framework/Versions/A/Resources/Info.plist", "6.12.2")
        with self.assertRaisesRegex(ValueError, "QtCore.framework"):
            SBOM.validate_bundle_release_context(self.app)

    def test_user_relink_marker_rejected_even_with_exact_official_context(self):
        SBOM.validate_bundle_release_context(self.app)
        marker = self.app / "Contents/Resources/USER-RELINK-PROVENANCE.json"
        marker.write_text('{"profile":"local-user-relink","official_provenance":false}')
        with self.assertRaisesRegex(ValueError, "User-relink bundle"):
            SBOM.validate_bundle_release_context(self.app)
        marker.unlink()
        marker.symlink_to("missing")
        with self.assertRaisesRegex(ValueError, "User-relink bundle"):
            SBOM.validate_bundle_release_context(self.app)
        marker.unlink()
        info = self.app / "Contents/Info.plist"
        info.write_bytes(plistlib.dumps({"CFBundleIdentifier": "io.github.alexander6shevtsov.StorageCleaner.UserRelink"}))
        with self.assertRaisesRegex(ValueError, "User-relink bundle identifier"):
            SBOM.validate_bundle_release_context(self.app)

    def test_direct_document_builder_rejects_user_context(self):
        with self.assertRaisesRegex(ValueError, "User-relink inventory"):
            SBOM.build_document({"CFBundleIdentifier": "io.github.alexander6shevtsov.StorageCleaner.UserRelink"}, {}, [])
        with self.assertRaisesRegex(ValueError, "User-relink inventory"):
            SBOM.build_document({}, {}, [{"name": "Contents/Resources/USER-RELINK-PROVENANCE.json"}])

    def test_unexpected_framework_rejected(self):
        (self.qt / "QtPdf.framework").mkdir()
        with self.assertRaisesRegex(ValueError, "frameworks"):
            SBOM.validate_bundle_release_context(self.app)

    def test_supplier_version_mismatch_and_extra_document_rejected(self):
        supplier = self.licenses / "shiboken6-6.12.1.spdx"
        original = supplier.read_text()
        supplier.write_text(original.replace("PackageVersion: 6.12.1", "PackageVersion: 6.12.2"))
        with self.assertRaisesRegex(ValueError, "supplier SPDX version"):
            SBOM.validate_bundle_release_context(self.app)
        supplier.write_text(original)
        (self.licenses / "shiboken6-6.12.2.spdx").write_text(original)
        with self.assertRaisesRegex(ValueError, "supplier SPDX"):
            SBOM.validate_bundle_release_context(self.app)

    def test_python_framework_version_mismatch(self):
        self.write_plist(self.frameworks / "Python.framework/Versions/3.14/Resources/Info.plist", "3.14.12")
        with self.assertRaisesRegex(ValueError, "Python framework"):
            SBOM.validate_bundle_release_context(self.app)

    def test_release_lock_changes_require_new_attribution_review(self):
        config = self.root / "packaging/macos"
        config.mkdir(parents=True)
        for filename in ("requirements-qt.txt", ".python-version"):
            shutil.copyfile(MODULE_DIR.parents[1] / filename, self.root / filename)
        shutil.copyfile(MODULE_DIR / "requirements.txt", config / "requirements.txt")
        with patch.object(SBOM, "__file__", str(config / "generate_sbom.py")):
            SBOM.validate_release_configuration()
            lock = config / "requirements.txt"
            original = lock.read_text()
            lock.write_text(original.replace("PySide6-Essentials==6.12.1", "PySide6-Essentials==6.12.2"))
            with self.assertRaisesRegex(ValueError, "pyside6-essentials"):
                SBOM.validate_release_configuration()
            lock.write_text(original.replace("PySide6-Essentials==", "PySide6-Essentials>="))
            with self.assertRaisesRegex(ValueError, "Invalid dependency lock line"):
                SBOM.validate_release_configuration()
            for package, checksum in SBOM.LOCKED_WHEEL_SHA256.items():
                with self.subTest(package=package):
                    lock.write_text(original.replace(checksum, "0" * 64))
                    with self.assertRaisesRegex(ValueError, package + ": unexpected wheel SHA-256"):
                        SBOM.validate_release_configuration()
            lock.write_text(original)
            source_lock = self.root / "requirements-qt.txt"
            source_lock.write_text(source_lock.read_text() + "shiboken6==6.12.2\n")
            with self.assertRaisesRegex(ValueError, "shiboken6"):
                SBOM.validate_release_configuration()

    def test_missing_or_malformed_manifest_rejected_before_inventory(self):
        fake = self.root / "sbom-audited-evidence.json"
        with patch.object(SBOM, "AUDITED_EVIDENCE", fake):
            for content in (None, "not-json", '{"groups": {}}'):
                with self.subTest(content=content):
                    if content is not None:
                        fake.write_text(content)
                    with self.assertRaisesRegex(ValueError, "Invalid or missing audited evidence manifest"):
                        SBOM.validate_release_configuration()

    def test_updated_runtime_context_requires_review(self):
        with patch.dict(SBOM.EXPECTED_RUNTIME, {"qt": "6.12.2"}):
            with self.assertRaisesRegex(ValueError, "updated runtime"):
                SBOM.validate_release_configuration()

    def test_expat_notice_required_by_cli_and_bundle_verifier(self):
        import verify_bundle
        info = self.app / "Contents/Info.plist"
        info.write_bytes(plistlib.dumps({
            "CFBundleIdentifier": "io.github.alexander6shevtsov.StorageCleaner",
            "CFBundleExecutable": "StorageCleaner",
            "CFBundlePackageType": "APPL",
            "CFBundleShortVersionString": "1.1.0",
            "CFBundleVersion": "1.1.0",
            "CFBundleIconFile": "app_icon.icns",
            "LSMinimumSystemVersion": "26.0",
        }))
        dmg = self.root / "test-image.dmg"
        dmg.write_bytes(b"synthetic metadata-only fixture")
        output = self.root / "output.json"
        with self.assertRaisesRegex(SystemExit, "Expat-2.11.0.txt"):
            verify_bundle.verify_bundle(self.app, "1.1.0")
        with patch.object(sys, "argv", ["generate_sbom.py", str(self.app), str(dmg), str(output)]):
            with self.assertRaisesRegex(SystemExit, "Expat-2.11.0.txt"):
                SBOM.main()
        self.assertFalse(output.exists())

    def test_expat_notice_missing_and_tampered_rejected(self):
        resources = self.licenses.parent
        notice = self.licenses / "Expat-2.11.0.txt"
        with self.assertRaisesRegex(SystemExit, "Bundle file missing"):
            SBOM.verify_expat_notice(resources)
        shutil.copyfile(MODULE_DIR / "licenses/Expat-2.11.0.txt", notice)
        SBOM.verify_expat_notice(resources)
        notice.write_text("tampered")
        with self.assertRaisesRegex(SystemExit, "Expat 2.11.0"):
            SBOM.verify_expat_notice(resources)


if __name__ == "__main__":
    unittest.main()
