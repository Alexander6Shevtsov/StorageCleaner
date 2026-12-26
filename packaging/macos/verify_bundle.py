import hashlib
import json
import os
import plistlib
import re
import subprocess
import sys
from pathlib import Path


MACHO_MAGIC = {
    bytes.fromhex(value)
    for value in ("feedface", "cefaedfe", "feedfacf", "cffaedfe",
                  "cafebabe", "bebafeca", "cafebabf", "bfbafeca")
}
SYSTEM_PREFIXES = ("/usr/lib/", "/System/Library/")
RELATIVE_PREFIXES = ("@rpath/", "@loader_path/", "@executable_path/")
EXPAT_LICENSE_SHA256 = "31b15de82aa19a845156169a17a5488bf597e561b2c318d159ed583139b25e87"
USER_RELINK_IDENTIFIER = "io.github.alexander6shevtsov.StorageCleaner.UserRelink"
USER_RELINK_PROVENANCE = "USER-RELINK-PROVENANCE.json"
NUMPY_LICENSE_SHA256 = "1be1df33863f97a7bc1c4d67980bd6c69c9a6fef0a5ee76e6ad6cb91e56e8491"


def verify_expat_notice(resources: Path) -> None:
    notice = resources / "Licenses/Expat-2.11.0.txt"
    if not notice.is_file():
        raise SystemExit(f"Bundle file missing: {notice}")
    if hashlib.sha256(notice.read_bytes()).hexdigest() != EXPAT_LICENSE_SHA256:
        raise SystemExit(f"Bundle license does not match the upstream Expat 2.11.0 text: {notice}")


def bundle_file_identities(app: Path) -> dict[str, tuple[str, str]]:
    if app.is_symlink() or not app.is_dir():
        raise ValueError(f"Not an application directory: {app}")
    identities = {}
    for path in sorted(app.rglob("*")):
        relative = path.relative_to(app).as_posix()
        if path.is_symlink():
            identities[relative] = ("symlink", os.readlink(path))
        elif path.is_file():
            with path.open("rb") as stream:
                identities[relative] = ("sha256", hashlib.file_digest(stream, "sha256").hexdigest())
        elif not path.is_dir():
            raise ValueError(f"Unsupported bundle entry: {relative}")
    if not identities:
        raise ValueError("Empty bundle inventory")
    return identities


def verify_matching_inventory(reference: Path, candidate: Path) -> int:
    expected = bundle_file_identities(reference)
    observed = bundle_file_identities(candidate)
    missing = expected.keys() - observed.keys()
    unexpected = observed.keys() - expected.keys()
    changed = {name for name in expected.keys() & observed.keys()
               if expected[name] != observed[name]}
    if missing or unexpected or changed:
        details = "; ".join(
            f"{label}={len(names)}: {', '.join(sorted(names)[:10])}"
            for label, names in (("missing", missing), ("unexpected", unexpected), ("changed", changed))
            if names
        )
        raise ValueError(f"Bundle inventory mismatch: {details}")
    return len(observed)


def version_tuple(version: str) -> tuple[int, ...]:
    parts = tuple(map(int, version.split(".")))
    return parts + (0,) * (3 - len(parts))


def reject_user_profile(app: Path) -> None:
    marker = app / "Contents/Resources" / USER_RELINK_PROVENANCE
    if marker.exists() or marker.is_symlink():
        raise ValueError("User-relink bundle is not eligible for official verification or provenance")
    info = app / "Contents/Info.plist"
    if info.is_file():
        with info.open("rb") as stream:
            if plistlib.load(stream).get("CFBundleIdentifier") == USER_RELINK_IDENTIFIER:
                raise ValueError("User-relink bundle identifier is not eligible for official provenance")


def verify_user_context(app: Path, user_provenance: Path) -> dict:
    marker = app / "Contents/Resources" / USER_RELINK_PROVENANCE
    if (not marker.is_file() or not marker.resolve(strict=True).is_relative_to((app / "Contents").resolve(strict=True))
            or marker.read_bytes() != user_provenance.read_bytes()):
        raise SystemExit("Missing or differing user-relink provenance resource")
    plan = json.loads(marker.read_text(encoding="utf-8"))
    if (plan.get("profile") != "local-user-relink" or plan.get("official_provenance") is not False
            or plan.get("release_eligible") is not False or plan.get("installed_wheel_members_verified") is not True
            or not isinstance(plan.get("build_id"), str) or not re.fullmatch(r"[0-9a-f]{64}", plan["build_id"])):
        raise SystemExit("Invalid user-relink provenance flags")
    if any(path.suffix.lower() == ".spdx" for path in app.rglob("*")):
        raise SystemExit("Unverified supplier SPDX must not be bundled in the user-relink profile")
    for name in ("UPSTREAM_REFERENCE_THIRD_PARTY_NOTICES.md", "LGPL_USER_REBUILD.md", "LGPL_USER_REBUILD.en.md"):
        if not (app / "Contents/Resources/Licenses" / name).is_file():
            raise SystemExit(f"Missing user-relink reference/instruction: {name}")
    expected = {
        *(f"PySide6/{name}.abi3.so" for name in ("QtCore", "QtDBus", "QtGui", "QtNetwork", "QtSvg", "QtWidgets")),
        *(f"PySide6/Qt/lib/{name}.framework/Versions/A/{name}"
          for name in ("QtCore", "QtDBus", "QtGui", "QtNetwork", "QtSvg", "QtWidgets")),
        "PySide6/libpyside6.abi3.6.12.dylib", "PySide6/Qt/plugins/platforms/libqcocoa.dylib",
        "PySide6/Qt/plugins/styles/libqmacstyle.dylib", "shiboken6/Shiboken.abi3.so",
        "shiboken6/libshiboken6.abi3.6.12.dylib",
    }
    planned = [item["path"] for wheel in plan.get("wheels", []) for item in wheel["required_carriers"]]
    if len(planned) != len(expected) or set(planned) != expected:
        raise SystemExit("User-relink provenance misses required native carriers")
    frameworks = (app / "Contents/Frameworks").resolve(strict=True)
    for name in expected:
        path = frameworks / name
        if (not path.is_file() or path.is_symlink() or not path.resolve(strict=True).is_relative_to(frameworks)):
            raise SystemExit(f"Missing or unsafe user-relink carrier: {name}")
        with path.open("rb") as stream:
            if stream.read(4) not in MACHO_MAGIC:
                raise SystemExit(f"User-relink carrier is not Mach-O: {name}")
    return plan


def verify_bundle(app: Path, version: str, *, user_provenance: Path | None = None) -> None:
    if user_provenance is None:
        reject_user_profile(app)
        user_plan = None
    else:
        user_plan = verify_user_context(app, user_provenance)
    contents = app / "Contents"
    info_path = contents / "Info.plist"
    with info_path.open("rb") as stream:
        info = plistlib.load(stream)
    expected = {
        "CFBundleIdentifier": ("io.github.alexander6shevtsov.StorageCleaner" if user_plan is None
                               else USER_RELINK_IDENTIFIER),
        "CFBundleExecutable": "StorageCleaner",
        "CFBundlePackageType": "APPL",
        "CFBundleShortVersionString": version,
        "CFBundleVersion": version,
        "CFBundleIconFile": "app_icon.icns",
    }
    for key, value in expected.items():
        if info.get(key) != value:
            raise SystemExit(f"{info_path}: expected {key}={value}")

    resources = contents / "Resources"
    verify_expat_notice(resources)
    numpy_license = resources / "Licenses/NumPy-2.4.6.txt"
    for path in (
        contents / "MacOS/StorageCleaner",
        resources / "app_icon.icns",
        resources / "assets/app_icon.png",
        resources / "PySide6/Qt/plugins/platforms/libqcocoa.dylib",
        resources / "PySide6/Qt/plugins/styles/libqmacstyle.dylib",
        resources / "PySide6/Qt/translations/qtbase_ru.qm",
        resources / "Licenses/LICENSE",
        resources / "Licenses/THIRD_PARTY_NOTICES.md",
        resources / "Licenses/LGPL_RELINKING.md",
        resources / "Licenses/LGPL_SOURCES.md",
        resources / "Licenses/LGPL-3.0.txt",
        resources / "Licenses/GPL-3.0.txt",
        numpy_license,
        resources / "Licenses/CPython-3.14.11.txt",
        resources / "Licenses/CPython-third-party.rst",
        resources / "Licenses/OpenSSL-3.5.10.txt",
        resources / "Licenses/Zstandard-1.6.0.txt",
        resources / "Licenses/HACL-star-8ba599b.txt",
        resources / "Licenses/libmpdec-4.0.1.txt",
        resources / "LGPLSources/fetch_lgpl_sources.py",
        resources / "LGPLSources/lgpl-sources.json",
    ):
        if not path.is_file():
            raise SystemExit(f"Bundle file missing: {path}")
    source_licenses = Path(__file__).resolve().parent / "licenses"
    for filename in ("CPython-3.14.11.txt", "CPython-third-party.rst", "OpenSSL-3.5.10.txt",
                     "Zstandard-1.6.0.txt"):
        if (resources / "Licenses" / filename).read_bytes() != (source_licenses / filename).read_bytes():
            raise SystemExit(f"Bundle license differs from the locked source resource: {filename}")
    if hashlib.sha256(numpy_license.read_bytes()).hexdigest() != NUMPY_LICENSE_SHA256:
        raise SystemExit(f"Bundle license does not match the upstream NumPy 2.4.6 text: {numpy_license}")
    if {path.name for path in (resources / "PySide6/Qt/translations").glob("*.qm")} != {"qtbase_ru.qm"}:
        raise SystemExit("Unexpected Qt translation catalog")
    if user_plan is None:
        for package in ("pyside6-essentials", "shiboken6"):
            if not any((resources / "Licenses").glob(f"{package}-*.spdx")):
                raise SystemExit(f"Bundle SBOM missing for {package}")
    elif version_tuple(info["LSMinimumSystemVersion"]) != version_tuple(user_plan["target_macos"]):
        raise SystemExit("User-relink bundle minimum macOS differs from verified plan")

    minimum = version_tuple(info["LSMinimumSystemVersion"])
    binaries = []
    for path in sorted(contents.rglob("*")):
        relative = path.relative_to(contents)
        if any("tkinter" in part.lower() or part.lower().startswith(("tcl", "tk.framework"))
               for part in relative.parts):
            raise SystemExit(f"Unexpected Tk/Tcl component: {relative}")
        if path.is_symlink():
            if path.readlink().is_absolute() or not path.resolve(strict=True).is_relative_to(contents):
                raise SystemExit(f"Symlink is not portable within the bundle: {relative}")
            continue
        if not path.is_file():
            continue
        with path.open("rb") as stream:
            if stream.read(4) not in MACHO_MAGIC:
                continue
        architecture = subprocess.check_output(["lipo", "-archs", path], text=True).strip()
        if architecture != "arm64":
            raise SystemExit(f"{relative}: expected arm64, found {architecture}")

        commands = subprocess.check_output(["otool", "-l", path], text=True)
        platform = re.search(r"^\s*platform\s+(\S+)$", commands, re.MULTILINE)
        if platform and platform[1].lower() not in ("1", "macos"):
            raise SystemExit(f"{relative}: unexpected Mach-O platform {platform[1]}")
        target = re.search(r"^\s*minos\s+(\S+)$", commands, re.MULTILINE)
        if target is None:
            target = re.search(r"LC_VERSION_MIN_MACOSX\n[^\n]*\n\s*version\s+(\S+)", commands)
        if target is None:
            raise SystemExit(f"{relative}: missing macOS deployment target")
        for reference in re.findall(r"^\s+(?:name|path) (.+?) \(offset \d+\)$",
                                    commands, re.MULTILINE):
            if (reference not in ("@loader_path", "@executable_path")
                    and not reference.startswith(SYSTEM_PREFIXES + RELATIVE_PREFIXES)):
                raise SystemExit(f"{relative}: unexpected dylib or rpath: {reference}")
        binaries.append((version_tuple(target[1]), target[1], relative))

    if not binaries:
        raise SystemExit("No Mach-O binaries found")
    binary_minimum, display_version, binary_path = max(binaries)
    if binary_minimum > minimum:
        raise SystemExit(f"{binary_path} requires macOS {display_version}")
    print(f"{len(binaries)} arm64 Mach-O files, no non-system absolute library paths")
    print(f"Highest Mach-O minimum: macOS {display_version} ({binary_path})")
    print(f"Bundle minimum: macOS {info['LSMinimumSystemVersion']}")


if __name__ == "__main__":
    verify_bundle(Path(sys.argv[1]).resolve(strict=True), sys.argv[2])
