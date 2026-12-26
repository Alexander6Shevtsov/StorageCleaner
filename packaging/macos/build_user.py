"""Prepare or, only with explicit --execute, build a private user-relink app (no DMG or official SBOM)."""
import argparse
import hashlib
import json
import os
import platform
import re
import secrets
import shutil
import ssl
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

from lgpl_prepare import (HERE, OFFICIAL_LOCK_SHA256, USER_PROVENANCE, check_wheel,
                          digest, load_json, macos_target, official_lock, regular_under,
                          require, user_plan)
from verify_bundle import bundle_file_identities, verify_bundle


def validate_plan(wheelhouse, plan_dir):
    require(digest(HERE / "requirements.txt") == OFFICIAL_LOCK_SHA256,
            "Official wheel-lock changed; review the historical user profile")
    report = load_json(regular_under(plan_dir, "user-provenance.json"))
    require(isinstance(report, dict) and isinstance(report.get("wheels"), list),
            "Invalid user provenance")
    selection = {item["package"]: {"filename": item["filename"], "sha256": item["sha256"]}
                 for item in report["wheels"]}
    lock, current = user_plan(wheelhouse, selection, release_lock=HERE / "requirements.txt",
                              target_macos=macos_target(report["target_macos"]))
    require(current == report, "User provenance differs from verified wheel bytes/metadata; prepare again")
    require(regular_under(plan_dir, "user-wheel-lock.txt").read_bytes() == lock.encode(),
            "User lock differs from verified input plan")
    return lock, report


def copy_verified_wheel(source, destination, expected):
    with os.fdopen(os.open(source, os.O_RDONLY | os.O_NOFOLLOW), "rb") as stream:
        initial = os.fstat(stream.fileno())
        require(stat.S_ISREG(initial.st_mode), "Wheel staging input is not a regular file")
        sha = hashlib.sha256()
        with destination.open("xb") as output:
            for block in iter(lambda: stream.read(1024 * 1024), b""):
                sha.update(block)
                output.write(block)
        final = os.fstat(stream.fileno())
        require(sha.hexdigest() == expected and
                (initial.st_size, initial.st_mtime_ns, initial.st_ctime_ns)
                == (final.st_size, final.st_mtime_ns, final.st_ctime_ns),
                f"Wheel changed during staging: {source.name}")


def verify_installed(wheelhouse, report, site_packages):
    locked = official_lock(HERE / "requirements.txt")
    target = macos_target(report["target_macos"])
    for item in report["wheels"]:
        current = check_wheel(regular_under(wheelhouse, item["filename"]), item["package"],
                              item["sha256"], locked[item["package"]][1], target,
                              installed=site_packages, strict_installed=True)
        require(current == item, "Installed wheel differs from verified user plan")


def pip_commands(python, wheelhouse, lock_file):
    return [
        [str(python), "-IB", "-m", "pip", "--isolated", "install", "--no-index",
         "--find-links", str(wheelhouse), "--require-hashes", "--only-binary=:all:",
         "--no-cache-dir", "--disable-pip-version-check", "--no-input", "--no-compile", "-r", str(lock_file)],
        [str(python), "-IB", "-m", "pip", "--isolated", "check"],
    ]


def validate_host(target):
    from compression import zstd
    require((sys.platform, platform.machine(), sys.version_info[:3]) == ("darwin", "arm64", (3, 14, 11)),
            "Use native CPython 3.14.11 on Apple Silicon")
    require(ssl.OPENSSL_VERSION_NUMBER == 0x305000A0 and zstd.zstd_version_info == (1, 6, 0),
            "Use the locked CPython/OpenSSL/Zstandard runtime")
    require(macos_target(platform.mac_ver()[0]) >= target, "Host macOS is older than the selected target")


def new_output_path(path):
    require(not path.exists() and not path.is_symlink() and path.name not in ("", ".", ".."),
            "Output already exists or is unsafe")
    parent = path.parent.resolve(strict=True)
    require(parent.is_dir(), "Select a new output directory under an existing parent")
    candidate = parent / path.name
    require(not candidate.exists() and not candidate.is_symlink(), "Output already exists")
    return candidate


SOURCE_DIRS = ("assets", "core", "models", "services", "qt_ui", "ui", "packaging/macos/licenses")
SOURCE_FILES = (
    ".python-version", "LICENSE", "main.py", "main_qt.py", "app_version.py", "app_resources.py",
    "requirements-qt.txt", "packaging/macos/requirements.txt", "packaging/macos/StorageCleaner-user.spec",
    "packaging/macos/build_user.py", "packaging/macos/lgpl_prepare.py", "packaging/macos/verify_bundle.py",
    "packaging/macos/user_relink_entry.py", "packaging/macos/user_relink_bootstrap.py",
    "packaging/macos/fetch_lgpl_sources.py", "packaging/macos/lgpl-sources.json",
    "docs/THIRD_PARTY_NOTICES.md", "docs/LGPL_RELINKING.md", "docs/LGPL_SOURCES.md",
    "docs/LGPL_USER_REBUILD.md", "docs/LGPL_USER_REBUILD.en.md",
)


def source_inputs(project, directories=SOURCE_DIRS, filenames=SOURCE_FILES):
    # Read selected application/build/license roots only, never unrelated files.
    names = set(filenames)
    for name in directories:
        directory = project / name
        require(directory.is_dir() and not directory.is_symlink(), f"Missing source root: {name}")
        for path in directory.rglob("*"):
            require(not path.is_symlink(), f"Symlink in source input: {path.relative_to(project)}")
            if path.is_file():
                require(path.suffix != ".pyc" and "__pycache__" not in path.parts,
                        "Use a clean source export without bytecode caches")
                names.add(path.relative_to(project).as_posix())
            else:
                require(path.is_dir(), f"Unsupported source entry: {path.relative_to(project)}")
    files = {name: digest(regular_under(project, name)) for name in sorted(names)}
    identity = hashlib.sha256(json.dumps(files, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    return {"source_inventory_sha256": identity, "source_files": files,
            "source_scope": "Selected source/assets/build/license roots; not a complete CAC or VCS attestation"}


def frozen_carriers(app, report, environment):
    records = []
    for wheel in report["wheels"]:
        for carrier in wheel["required_carriers"]:
            path = app / "Contents/Frameworks" / carrier["path"]
            architecture = subprocess.check_output(["/usr/bin/lipo", "-archs", str(path)],
                                                   env=environment, text=True).strip()
            require(architecture == "arm64", f"Unexpected frozen carrier architecture: {carrier['path']}")
            commands = subprocess.check_output(["/usr/bin/otool", "-l", str(path)],
                                               env=environment, text=True)
            uuids = re.findall(r"^\s*uuid\s+([0-9a-fA-F-]{36})$", commands, re.MULTILINE)
            require(len(uuids) <= 1, f"Ambiguous carrier UUID: {carrier['path']}")
            records.append({"path": path.relative_to(app).as_posix(), "architecture": architecture,
                            "frozen_sha256": digest(path), "frozen_uuid": uuids[0] if uuids else None,
                            "input_wheel_member_sha256": carrier["sha256"],
                            "code_correspondence": "UNVERIFIED_AFTER_FREEZE"})
    return records


def execute(wheelhouse, plan_dir, output):
    lock, report = validate_plan(wheelhouse, plan_dir)
    validate_host(macos_target(report["target_macos"]))
    output = new_output_path(output)
    source = source_inputs(HERE.parents[1])
    # Private workspace and no original source/official build environment changes.
    with tempfile.TemporaryDirectory(prefix=".storagecleaner-user-relink-", dir=output.parent) as temp:
        work = Path(temp)
        staged = work / "wheelhouse"
        staged.mkdir()
        for item in report["wheels"] + report["tool_wheels"]:
            copy_verified_wheel(regular_under(wheelhouse, item["filename"]), staged / item["filename"], item["sha256"])
        require(validate_plan(staged, plan_dir) == (lock, report), "Private staging differs from user plan")
        lock_file = work / "user-wheel-lock.txt"
        lock_file.write_text(lock, encoding="utf-8")
        environment = {"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "HOME": str(work),
                       "TMPDIR": str(work), "LANG": "en_US.UTF-8", "PYTHONHASHSEED": "0",
                       "PYINSTALLER_CONFIG_DIR": str(work / "cache"), "PIP_CONFIG_FILE": os.devnull}
        env_dir = work / "venv"
        subprocess.run([sys.executable, "-IB", "-m", "venv", str(env_dir)],
                       cwd=work, env=environment, check=True)
        python = env_dir / "bin/python"
        for command in pip_commands(python, staged, lock_file):
            subprocess.run(command, cwd=work, env=environment, check=True)
        verify_installed(staged, report, env_dir / "lib/python3.14/site-packages")
        # Verify selected bytes before PyInstaller runs (no official SBOM step).
        evidence = report | source | {
            "installed_wheel_members_verified": True,
            "build_id": secrets.token_hex(32),
            "wheel_validation": "all eight wheel hashes and original installed Qt members verified",
            "unresolved": report["unresolved"][:-1] + [
                "Runtime compatibility and final loaded native component identity have not been tested.",
                "Source completeness and public-release compliance remain unverified."],
        }
        evidence_file = work / USER_PROVENANCE
        evidence_file.write_text(json.dumps(evidence, indent=2) + "\n", encoding="utf-8")
        (work / "THIRD_PARTY_NOTICES.md").write_text(
            "# User-rebuilt StorageCleaner — not an official distribution\n\n"
            "StorageCleaner own code: MIT. Qt, PySide6 and Shiboken6 are LGPL-linked "
            "components in the original project; user's actual modifications, licenses and "
            "copyrights require verification. User-supplied linked libraries: see "
            "USER-RELINK-PROVENANCE.json in Resources. Historical copyright/third-party "
            "notices are preserved as UPSTREAM_REFERENCE_THIRD_PARTY_NOTICES.md in Licenses "
            "(reference only, not current user attribution). "
            "Bundled historical source/notice resources are upstream reference only; "
            "actual modified-component licenses and copyrights require separate verification. "
            "No official supplier SBOM, release attribution, complete corresponding source, "
            "or future redistribution compliance is certified. Applicable license rights remain unchanged.\n",
            encoding="utf-8")
        shutil.copyfile(HERE.parents[1] / "docs/THIRD_PARTY_NOTICES.md",
                        work / "UPSTREAM_REFERENCE_THIRD_PARTY_NOTICES.md")
        environment["STORAGECLEANER_USER_PROVENANCE"] = str(evidence_file)
        subprocess.run([str(python), "-B", "-m", "PyInstaller", "--noconfirm", "--clean",
                        "--distpath", str(work / "frozen"), "--workpath", str(work / "analysis"),
                        str(HERE / "StorageCleaner-user.spec")], cwd=work, env=environment, check=True)
        require(source_inputs(HERE.parents[1]) == source, "Application/build source changed during reconstruction")
        app = work / "frozen/StorageCleaner-user.app"
        version = subprocess.check_output([sys.executable, "-IB", str(HERE.parents[1] / "app_version.py")],
                                          cwd=work, env=environment, text=True).strip()
        subprocess.run(["/usr/bin/codesign", "--verify", "--deep", "--strict", str(app)],
                       cwd=work, env=environment, check=True)
        verify_bundle(app, version, user_provenance=evidence_file)
        publish = work / "verified-output"
        publish.mkdir()
        app.rename(publish / app.name)
        shutil.copyfile(lock_file, publish / lock_file.name)
        shutil.copyfile(evidence_file, publish / evidence_file.name)
        subprocess.run(["/usr/bin/codesign", "--verify", "--deep", "--strict", str(publish / app.name)],
                       cwd=work, env=environment, check=True)
        verify_bundle(publish / app.name, version, user_provenance=publish / evidence_file.name)
        records = frozen_carriers(publish / app.name, report, environment)
        identities = bundle_file_identities(publish / app.name)
        inventory = hashlib.sha256(json.dumps(identities, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        result_name = "USER-RELINK-RESULT.json"
        (publish / result_name).write_text(json.dumps({
            "profile": "local-user-relink", "official_provenance": False, "release_eligible": False,
            "user_provenance_sha256": digest(publish / evidence_file.name),
            "user_wheel_lock_sha256": digest(publish / lock_file.name),
            "source_inventory_sha256": source["source_inventory_sha256"],
            "bundle_inventory_sha256": inventory, "bundle_files_and_symlinks": len(identities),
            "frozen_carriers": records,
            "codesign_verified": True, "bundle_verified": True, "runtime_launch": "NOT_RUN",
            "modified_native_code_loaded": "UNVERIFIED",
        }, indent=2) + "\n", encoding="utf-8")
        # Reserve a previously absent output exclusively, then publish result
        # last. A partial output lacks the acceptance result and is not approved.
        output.mkdir(mode=0o700)
        for name in (app.name, lock_file.name, evidence_file.name, result_name):
            (publish / name).rename(output / name)
        print("Private user-relink app only. Runtime acceptance and license compliance remain unverified.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("wheelhouse", type=Path)
    parser.add_argument("plan", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--execute", action="store_true",
                        help="Explicitly authorize isolated offline venv/install and user-only rebuild")
    args = parser.parse_args()
    try:
        if args.execute:
            execute(args.wheelhouse, args.plan, args.output)
        else:
            new_output_path(args.output)
            validate_plan(args.wheelhouse, args.plan)
            print("User plan validated. No installation or build; use --execute only after approval.")
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"User-relink failed: {error}\n")


if __name__ == "__main__":
    main()
