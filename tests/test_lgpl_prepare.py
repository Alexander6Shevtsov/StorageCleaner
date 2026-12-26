import base64
import csv
import hashlib
import importlib.util
import io
import json
import struct
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout, redirect_stderr
from unittest.mock import patch
from pathlib import Path
from zipfile import ZipFile, ZipInfo

SCRIPT = Path(__file__).resolve().parents[1] / "packaging/macos/lgpl_prepare.py"
SPEC = importlib.util.spec_from_file_location("lgpl_prepare", SCRIPT)
prepare = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(prepare)
BUILD_SCRIPT = SCRIPT.with_name("build_user.py")
BUILD_SPEC = importlib.util.spec_from_file_location("lgpl_user_builder", BUILD_SCRIPT)
builder = importlib.util.module_from_spec(BUILD_SPEC)
with patch.dict(sys.modules, {"lgpl_prepare": prepare}), patch.object(sys, "path", [str(SCRIPT.parent), *sys.path]):
    BUILD_SPEC.loader.exec_module(builder)


def macho(cpu=0x0100000c, minimum=26 << 16):
    return (struct.pack("<8I", 0xfeedfacf, cpu, 0, 6, 1, 24, 0, 0)
            + struct.pack("<6I", 0x32, 24, 1, minimum, minimum, 0))


def make_wheel(root, package, *, version="6.12.1", metadata_version=None,
               tag="cp310-abi3-macosx_26_0_arm64", build_tag=None, dependency="6.12.1",
               python_requirement="<3.16,>=3.10", binary=None, missing=None, spdx=True,
               corrupt_record=False, additions=None, extra_member=None, symlink=False):
    dist = package.replace("-", "_")
    dist_info = f"{dist}-{version}.dist-info"
    label = "PySide6" if package == "pyside6-essentials" else "shiboken6"
    path = root / (f"{dist}-{version}-" + (build_tag + "-" if build_tag else "") + tag + ".whl")
    files = {name: macho() if binary is None else binary for name in prepare.CARRIERS[package] if name != missing}
    files[f"{label}/__init__.py"] = b"raise RuntimeError('must not import this wheel')\n"
    deps = f"Requires-Dist: shiboken6 == {dependency}\n" if package == "pyside6-essentials" else ""
    files[f"{dist_info}/METADATA"] = (f"Metadata-Version: 2.4\nName: {package}\n"
        f"Version: {metadata_version or version}\nRequires-Python: {python_requirement}\n{deps}").encode()
    files[f"{dist_info}/WHEEL"] = f"Wheel-Version: 1.0\nRoot-Is-Purelib: false\nTag: {tag}\n".encode()
    if spdx:
        files[f"{dist_info}/sboms/arbitrary-name.spdx"] = b"SPDXVersion: SPDX-2.3\nDocumentComment: Vendor reference\n"
    files.update(additions or {})
    record_path = f"{dist_info}/RECORD"
    record = io.StringIO(newline="")
    writer = csv.writer(record)
    for name, data in files.items():
        sha = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).decode().rstrip("=")
        writer.writerow([name, "sha256=" + ("0" * 43 if corrupt_record else sha), str(len(data))])
    writer.writerow([record_path, "", ""])
    files[record_path] = record.getvalue().encode()
    with ZipFile(path, "w") as archive:
        for name, data in files.items():
            if symlink and name == f"{label}/__init__.py":
                info = ZipInfo(name)
                info.create_system = 3
                info.external_attr = 0o120777 << 16
                archive.writestr(info, data)
            else:
                archive.writestr(name, data)
        if extra_member:
            archive.writestr(*extra_member)
    return path


def write_fixture_lock(root, selection=None):
    locked = prepare.official_lock(prepare.HERE / "requirements.txt")
    for package, filename in prepare.TOOL_WHEEL_FILENAMES.items():
        path = root / filename
        path.write_bytes(f"fixture: {package}".encode())
        locked[package] = (locked[package][0], prepare.digest(path))
    if selection is not None:
        locked.update({package: ("6.12.1", data["sha256"]) for package, data in selection.items()})
    lock_path = root / "requirements.txt"
    lock_path.write_text("".join(f"{name}=={version} " + chr(92) + "\n" + f"    --hash=sha256:{sha}\n"
                                 for name, (version, sha) in locked.items()))
    return lock_path


class LGPLPrepareTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.lock_path = write_fixture_lock(self.root)

    def selection(self):
        result = {}
        for package in prepare.CARRIERS:
            path = make_wheel(self.root, package)
            result[package] = {"filename": path.name, "sha256": prepare.digest(path)}
        return result

    def test_manifest_pinned_inputs_and_control_source_inventory(self):
        mcs = prepare.load_json(prepare.HERE / "lgpl-mcs-manifest.json")
        original = prepare.load_json(prepare.HERE / "lgpl-sources.json")
        self.assertEqual(len(mcs["archives"]), 7)
        self.assertEqual({row["filename"]: {"url": row["url"], "sha256": row["sha256"]}
                          for row in mcs["archives"]}, original)
        self.assertEqual(mcs["scope"]["status"], "incomplete")
        self.assertTrue(mcs["unresolved"])
        cac = prepare.load_json(prepare.HERE / "lgpl-cac-manifest.json")
        self.assertEqual(cac["snapshots"]["control"]["revision"], "40478fab96ad6ec29b4a2d2ace712a94a9b2fdfb")
        self.assertEqual(cac["snapshots"]["preparation_base"]["revision"], "b8202df6b438aa3ff8aa910460902291fa35240e")

    def test_missing_sources_fail_and_cannot_report_release_ready(self):
        empty = self.root / "empty"
        empty.mkdir()
        result = prepare.source_preflight(empty, empty, "control")
        self.assertFalse(result["inputs_verified"])
        self.assertFalse(result["release_ready"])
        self.assertTrue(all(row["status"] == "MISSING_OR_MISMATCH" for row in result["files"]))

    def test_complete_known_input_fixture_is_still_not_release_ready(self):
        directory = self.root / "manifests"
        archives = self.root / "archives"
        cac = self.root / "cac"
        for path in (directory, archives, cac):
            path.mkdir()
        sha = hashlib.sha256(b"synthetic").hexdigest()
        pinned = {f"archive-{index}": {"url": "https://example.invalid/source", "sha256": sha}
                  for index in range(7)}
        for name in pinned:
            (archives / name).write_bytes(b"synthetic")
        mcs = {"schema_version": 1, "scope": {"status": "incomplete"},
               "archives": [{"filename": name, **meta} for name, meta in pinned.items()],
               "unresolved": [{"id": "producer"}]}
        paths = ["LICENSE", "main_qt.py", "app_version.py", "app_resources.py", ".python-version",
                 "assets/app_icon.png", "assets/app_icon.icns",
                 "packaging/macos/StorageCleaner.spec", "packaging/macos/build.sh",
                 "packaging/macos/requirements.txt", "packaging/macos/verify_bundle.py",
                 "packaging/macos/fetch_lgpl_sources.py", "packaging/macos/lgpl-sources.json"]
        for name in paths:
            path = cac / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"synthetic")
        manifest = {"schema_version": 1, "snapshots": {"control": {
            "revision": "fixture", "files": [{"path": name, "sha256": sha} for name in paths]}}}
        for name, data in (("lgpl-sources.json", pinned), ("lgpl-mcs-manifest.json", mcs),
                           ("lgpl-cac-manifest.json", manifest)):
            (directory / name).write_text(json.dumps(data))
        result = prepare.source_preflight(archives, cac, "control", directory=directory)
        self.assertTrue(result["inputs_verified"])
        self.assertFalse(result["release_ready"])
        (cac / "shadow.py").write_bytes(b"extra")
        extra = prepare.source_preflight(archives, cac, "control", directory=directory)
        self.assertFalse(extra["inputs_verified"])
        self.assertIn("UNEXPECTED_PATH", {row["status"] for row in extra["files"]})

    def test_inventory_exact_bytes_missing_mismatch_and_symlink(self):
        (self.root / "file").write_bytes(b"exact")
        (self.root / "wrong").write_bytes(b"different")
        (self.root / "symlink").symlink_to(self.root / "file")
        sha = hashlib.sha256(b"exact").hexdigest()
        result = prepare.inventory_results(self.root, [{"path": name, "sha256": sha}
                                                        for name in ("file", "wrong", "missing", "symlink")], "path")
        self.assertEqual([row["status"] for row in result],
                         ["VERIFIED_SHA256"] + ["MISSING_OR_MISMATCH"] * 3)

    def test_user_plan_separates_provenance_and_retains_other_pins(self):
        selection = self.selection()
        lock, report = prepare.user_plan(self.root, selection, release_lock=self.lock_path)
        self.assertIn(selection["pyside6-essentials"]["sha256"], lock)
        self.assertIn(selection["shiboken6"]["sha256"], lock)
        original = prepare.official_lock(self.lock_path)
        for package, (_, sha) in original.items():
            if package not in prepare.CARRIERS:
                self.assertIn(sha, lock)
            else:
                self.assertNotIn(sha, lock)
        self.assertFalse(report["official_provenance"])
        self.assertFalse(report["release_eligible"])
        self.assertEqual(report["wheel_lock_sha256"], hashlib.sha256(lock.encode()).hexdigest())
        self.assertEqual(sum(len(w["required_carriers"]) for w in report["wheels"]), 17)
        self.assertTrue(all(w["runtime_abi_compatibility"] == "UNVERIFIED" for w in report["wheels"]))

    def test_cli_writes_new_output_only(self):
        selection = self.root / "selection.json"
        selection.write_text(json.dumps(self.selection()))
        output = self.root / "new"
        command = [str(SCRIPT), "prepare-user-lock", str(self.root), str(selection), str(output)]
        with patch.object(prepare, "HERE", self.root), patch.object(prepare, "OFFICIAL_LOCK_SHA256",
                prepare.digest(self.lock_path)), patch.object(sys, "argv", command), redirect_stdout(io.StringIO()):
            self.assertEqual(prepare.main(), 0)
            provenance = output / "user-provenance.json"
            original = provenance.read_bytes()
            self.assertFalse(json.loads(original)["official_provenance"])
            with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                prepare.main()
            self.assertEqual(original, provenance.read_bytes())

    def test_cli_missing_inputs_fails(self):
        run = subprocess.run([sys.executable, "-B", str(SCRIPT), "verify-sources",
                              str(self.root), str(self.root), "--snapshot", "control"],
                             capture_output=True, text=True)
        self.assertNotEqual(run.returncode, 0)
        self.assertFalse(json.loads(run.stdout)["release_ready"])

    def test_wrong_expected_sha(self):
        path = make_wheel(self.root, "shiboken6")
        with self.assertRaisesRegex(ValueError, "SHA-256 mismatch"):
            prepare.check_wheel(path, "shiboken6", "0" * 64, "1" * 64)

    def test_bad_version_wrong_arch_missing_core_stale_spdx_and_record(self):
        cases = [
            ({"metadata_version": "6.12.2"}, "original linked release"),
            ({"tag": "cp311-cp311-macosx_26_0_arm64"}, "ABI/tag"),
            ({"binary": macho(cpu=0x01000007)}, "ARM64"),
            ({"binary": macho(minimum=27 << 16)}, "deployment target"),
            ({"missing": "PySide6/QtCore.abi3.so"}, "Missing required native carrier"),
            ({"corrupt_record": True}, "RECORD hash mismatch"),
            ({"tag": "cp310-abi3-macosx_26_0_universal2"}, "thin Mach-O"),
        ]
        for arguments, pattern in cases:
            with self.subTest(arguments=arguments):
                path = make_wheel(self.root, "pyside6-essentials", **arguments)
                with self.assertRaisesRegex(ValueError, pattern):
                    prepare.check_wheel(path, "pyside6-essentials", prepare.digest(path), "1" * 64)

    def test_malicious_zip_paths_case_collisions_and_file_directory_collision(self):
        for name, pattern in (("../escape", "Unsafe path"), ("PySide6/../escape", "Unsafe path"),
                              ("PySide6/qtcore.abi3.so", "colliding"),
                              ("PySide6/QtCore.abi3.so/child", "file and directory"),
                              ("PySide6/qtcore.abi3.so/child", "alias"),
                              ("PySide6/qt/extra", "alias"),
                              ("PySide6/bad\x7fname", "Invalid relative path")):
            with self.subTest(name=name):
                path = make_wheel(self.root, "pyside6-essentials", additions={name: b"bad"})
                with self.assertRaisesRegex(ValueError, pattern):
                    prepare.check_wheel(path, "pyside6-essentials", prepare.digest(path), "1" * 64)

    def test_no_modification_does_not_become_user_relink_proof(self):
        selection = self.selection()
        lock_path = write_fixture_lock(self.root, selection)
        with self.assertRaisesRegex(ValueError, "No differing wheel bytes"):
            prepare.user_plan(self.root, selection, release_lock=lock_path)

    def test_selection_rejects_additional_package_and_path(self):
        selection = self.selection()
        selection["other"] = {}
        with self.assertRaisesRegex(ValueError, "Select exactly"):
            prepare.user_plan(self.root, selection, release_lock=self.lock_path)
        del selection["other"]
        selection["pyside6-essentials"]["filename"] = "../foo.whl"
        with self.assertRaisesRegex(ValueError, "Unsafe path"):
            prepare.user_plan(self.root, selection, release_lock=self.lock_path)

    def test_no_spdx_marker_or_name_required_and_all_spdx_unverified(self):
        path = make_wheel(self.root, "pyside6-essentials", spdx=False,
                          additions={"PySide6/reference.spdx": b"upstream", "PySide6/Qt/reference.spdx": b"stale"})
        report = prepare.check_wheel(path, "pyside6-essentials", prepare.digest(path), "0" * 64)
        self.assertEqual(len(report["spdx_documents_unverified_not_bundled"]), 2)
        path = make_wheel(self.root, "pyside6-essentials", spdx=False)
        report = prepare.check_wheel(path, "pyside6-essentials", prepare.digest(path), "0" * 64)
        self.assertEqual(report["spdx_documents_unverified_not_bundled"], [])

    def test_compatible_local_version_abi_tag_build_tag_and_higher_target(self):
        selection = self.selection()
        path = make_wheel(self.root, "pyside6-essentials", version="6.12.1+local.2",
                          tag="cp314-abi3-macosx_27_0_arm64", build_tag="1",
                          binary=macho(minimum=27 << 16), python_requirement=">=3.14,<3.15", spdx=False)
        selection["pyside6-essentials"] = {"filename": path.name, "sha256": prepare.digest(path)}
        lock, report = prepare.user_plan(self.root, selection, release_lock=self.lock_path,
                                         target_macos=prepare.macos_target("27.0"))
        self.assertIn("pyside6-essentials==6.12.1+local.2", lock)
        self.assertIn("shiboken6==6.12.1", lock)
        self.assertEqual(report["target_macos"], "27.0.0")
        self.assertTrue(all(w["runtime_abi_compatibility"] == "UNVERIFIED" for w in report["wheels"]))

    def test_mismatched_dependency_and_incompatible_python_rejected(self):
        selection = self.selection()
        path = make_wheel(self.root, "pyside6-essentials", dependency="6.12.1+other")
        selection["pyside6-essentials"] = {"filename": path.name, "sha256": prepare.digest(path)}
        with self.assertRaisesRegex(ValueError, "Incompatible Shiboken6 dependency"):
            prepare.user_plan(self.root, selection, release_lock=self.lock_path)
        path = make_wheel(self.root, "shiboken6", python_requirement=">=3.15")
        with self.assertRaisesRegex(ValueError, "Requires-Python"):
            prepare.check_wheel(path, "shiboken6", prepare.digest(path), "1" * 64)

    def test_six_tool_wheels_are_required_and_hash_matched(self):
        selection = self.selection()
        path = self.root / prepare.TOOL_WHEEL_FILENAMES["packaging"]
        path.unlink()
        with self.assertRaisesRegex(ValueError, "Missing regular file"):
            prepare.user_plan(self.root, selection, release_lock=self.lock_path)
        path.write_bytes(b"tampered")
        with self.assertRaisesRegex(ValueError, "Pinned tooling wheel SHA"):
            prepare.user_plan(self.root, selection, release_lock=self.lock_path)

    def test_extra_record_member_and_symlink_rejected(self):
        for kwargs, expected in (({"extra_member": ("PySide6/unlisted", b"extra")}, "RECORD does not cover"),
                                 ({"symlink": True}, "Non-regular wheel member")):
            with self.subTest(kwargs=kwargs):
                path = make_wheel(self.root, "pyside6-essentials", **kwargs)
                with self.assertRaisesRegex(ValueError, expected):
                    prepare.check_wheel(path, "pyside6-essentials", prepare.digest(path), "1" * 64)

    def test_raw_nul_zip_filename_and_malformed_native_headers_rejected(self):
        path = make_wheel(self.root, "pyside6-essentials",
                          additions={"PySide6/evilx": b"fixture"})
        data = path.read_bytes().replace(b"PySide6/evilx", b"PySide6/evil" + bytes([0]))
        path.write_bytes(data)
        with self.assertRaisesRegex(ValueError, "Truncated ZIP member name"):
            prepare.check_wheel(path, "pyside6-essentials", prepare.digest(path), "1" * 64)
        bad = macho()[:-4] + struct.pack("<I", 1)
        path = make_wheel(self.root, "shiboken6", binary=bad)
        with self.assertRaisesRegex(ValueError, "LC_BUILD_VERSION tools"):
            prepare.check_wheel(path, "shiboken6", prepare.digest(path), "1" * 64)
        fat = b"\xca\xfe\xba\xbe" + struct.pack(">I", 1) + struct.pack(">IIIII", 0x0100000c, 0, 4096, 100, 0)
        path = make_wheel(self.root, "shiboken6", binary=fat)
        with self.assertRaisesRegex(ValueError, "slice bounds"):
            prepare.check_wheel(path, "shiboken6", prepare.digest(path), "1" * 64)

    def test_installed_members_exact_and_no_extra_package_files(self):
        path = make_wheel(self.root, "pyside6-essentials")
        installed = self.root / "site-packages"
        installed.mkdir()
        with ZipFile(path) as archive:
            archive.extractall(installed)
        sha = prepare.digest(path)
        prepare.check_wheel(path, "pyside6-essentials", sha, "1" * 64, installed=installed, strict_installed=True)
        extra = installed / "PySide6/unlisted.py"
        extra.write_text("bad")
        with self.assertRaisesRegex(ValueError, "Unexpected installed wheel path"):
            prepare.check_wheel(path, "pyside6-essentials", sha, "1" * 64, installed=installed, strict_installed=True)
        extra.unlink()
        (installed / "PySide6/QtCore.abi3.so").write_bytes(b"not the pinned carrier")
        with self.assertRaisesRegex(ValueError, "Installed wheel member differs"):
            prepare.check_wheel(path, "pyside6-essentials", sha, "1" * 64, installed=installed)

    def test_builder_rechecks_plan_and_does_not_call_install(self):
        selection = self.selection()
        lock, report = prepare.user_plan(self.root, selection, release_lock=self.lock_path)
        plan = self.root / "plan"
        plan.mkdir()
        (plan / "user-wheel-lock.txt").write_text(lock)
        (plan / "user-provenance.json").write_text(json.dumps(report))
        output = self.root / "not-created"
        with patch.object(builder, "HERE", self.root), patch.object(builder, "OFFICIAL_LOCK_SHA256",
                prepare.digest(self.lock_path)), patch.object(builder.subprocess, "run") as run:
            self.assertEqual(builder.validate_plan(self.root, plan), (lock, report))
            with patch.object(sys, "argv", [str(BUILD_SCRIPT), str(self.root), str(plan), str(output)]), redirect_stdout(io.StringIO()):
                builder.main()
            run.assert_not_called()
            self.assertFalse(output.exists())
            report["official_provenance"] = True
            (plan / "user-provenance.json").write_text(json.dumps(report))
            with self.assertRaisesRegex(ValueError, "User provenance differs"):
                builder.validate_plan(self.root, plan)
            report["official_provenance"] = False
            (plan / "user-provenance.json").write_text(json.dumps(report))
            (plan / "user-wheel-lock.txt").write_text("tampered")
            with self.assertRaisesRegex(ValueError, "User lock differs"):
                builder.validate_plan(self.root, plan)

    def test_output_path_canonicalizes_parent_and_rejects_existing_leaf(self):
        parent = self.root / "parent"
        parent.mkdir()
        alias = self.root / "alias"
        alias.symlink_to(parent, target_is_directory=True)
        self.assertEqual(builder.new_output_path(alias / "new"), parent.resolve() / "new")
        dangling = alias / "dangling"
        dangling.symlink_to(parent / "missing")
        with self.assertRaisesRegex(ValueError, "Output already exists"):
            builder.new_output_path(dangling)
        relative = Path.cwd().relative_to(Path.cwd()) / "nonexistent-output-for-path-test"
        self.assertEqual(builder.new_output_path(relative), Path.cwd().resolve() / relative)

    def test_source_fingerprint_detects_changes_without_unrelated_paths(self):
        project = self.root / "project"
        project.mkdir()
        (project / "core").mkdir()
        (project / "core/module.py").write_bytes(b"old")
        (project / "main.py").write_bytes(b"main")
        (project / "unrelated").write_text("must not be inventoried")
        inventory = builder.source_inputs(project, directories=("core",), filenames=("main.py",))
        self.assertEqual(set(inventory["source_files"]), {"core/module.py", "main.py"})
        (project / "core/module.py").write_bytes(b"new")
        changed = builder.source_inputs(project, directories=("core",), filenames=("main.py",))
        self.assertNotEqual(inventory["source_inventory_sha256"], changed["source_inventory_sha256"])

    def test_frozen_carrier_report_does_not_assert_identity(self):
        app = self.root / "test.app"
        path = app / "Contents/Frameworks/PySide6/QtCore.abi3.so"
        path.parent.mkdir(parents=True)
        path.write_bytes(b"frozen fixture not executable")
        report = {"wheels": [{"required_carriers": [{"path": "PySide6/QtCore.abi3.so", "sha256": "0" * 64}]}]}
        with patch.object(builder.subprocess, "check_output", side_effect=["arm64\n",
                "    uuid 11111111-1111-1111-1111-111111111111\n"]):
            result = builder.frozen_carriers(app, report, {})
        self.assertEqual(result[0]["frozen_sha256"], prepare.digest(path))
        self.assertEqual(result[0]["input_wheel_member_sha256"], "0" * 64)
        self.assertEqual(result[0]["code_correspondence"], "UNVERIFIED_AFTER_FREEZE")

    def test_builder_pip_requires_offline_user_lock_and_stage_rejects_mismatch(self):
        commands = builder.pip_commands(Path("private-python"), Path("private-wheelhouse"), Path("user-lock"))
        command = commands[0]
        for flag in ("--no-index", "--require-hashes", "--only-binary=:all:", "--no-compile", "user-lock"):
            self.assertIn(flag, command)
        self.assertNotIn("requirements.txt", command)
        p = self.root / "input"
        p.write_bytes(b"exact")
        out = self.root / "copy"
        builder.copy_verified_wheel(p, out, prepare.digest(p))
        self.assertEqual(out.read_bytes(), b"exact")
        with self.assertRaises(FileExistsError):
            builder.copy_verified_wheel(p, out, prepare.digest(p))
        with self.assertRaisesRegex(ValueError, "changed during staging"):
            builder.copy_verified_wheel(p, self.root / "bad-copy", "1" * 64)

    def test_duplicate_json_keys_fail(self):
        path = self.root / "selection.json"
        path.write_text('{"a":1,"a":2}')
        with self.assertRaisesRegex(ValueError, "Duplicate JSON"):
            prepare.load_json(path)
        path.write_text('{"a": NaN}')
        with self.assertRaisesRegex(ValueError, "Invalid JSON constant"):
            prepare.load_json(path)


if __name__ == "__main__":
    unittest.main()
