"""Offline preflight only: never installs, imports wheels, executes builds or modifies inputs."""
import argparse
import base64
import csv
import hashlib
import io
import json
import os
import re
import stat
import struct
import unicodedata
from email import policy
from email.parser import BytesParser
from pathlib import Path, PurePosixPath
from zipfile import ZipFile, BadZipFile, ZIP_STORED, ZIP_DEFLATED


HERE = Path(__file__).resolve().parent
VERSION = "6.12.1"
SHA256 = re.compile("[0-9a-f]{64}")
ABI_TAG = re.compile(r"cp3(10|11|12|13|14)-abi3-macosx_(\d+)_(\d+)_(arm64|universal2)")
LOCAL_VERSION = re.compile(r"6\.12\.1(?:\+[a-z0-9]+(?:[._][a-z0-9]+)*)?")
MINIMUM_MACOS = (26, 0, 0)
OFFICIAL_LOCK_SHA256 = "c1c4e9336de97af3d4b2e08902d5fb67990f26d84f60c49bd21c36da221f4e22"
USER_PROFILE = "local-user-relink"
USER_BUNDLE_IDENTIFIER = "io.github.alexander6shevtsov.StorageCleaner.UserRelink"
USER_PROVENANCE = "USER-RELINK-PROVENANCE.json"
TOOL_WHEEL_FILENAMES = {
    "altgraph": "altgraph-0.17.5-py2.py3-none-any.whl",
    "macholib": "macholib-1.16.4-py2.py3-none-any.whl",
    "packaging": "packaging-26.4-py3-none-any.whl",
    "pyinstaller": "pyinstaller-6.22.3-py3-none-macosx_10_13_universal2.whl",
    "pyinstaller-hooks-contrib": "pyinstaller_hooks_contrib-2026.11-py3-none-any.whl",
    "setuptools": "setuptools-84.2.1-py3-none-any.whl",
}
FRAMEWORKS = ("QtCore", "QtDBus", "QtGui", "QtNetwork", "QtSvg", "QtWidgets")
CARRIERS = {
    "pyside6-essentials": (
        *(f"PySide6/{name}.abi3.so" for name in FRAMEWORKS),
        *(f"PySide6/Qt/lib/{name}.framework/Versions/A/{name}" for name in FRAMEWORKS),
        "PySide6/libpyside6.abi3.6.12.dylib",
        "PySide6/Qt/plugins/platforms/libqcocoa.dylib",
        "PySide6/Qt/plugins/styles/libqmacstyle.dylib",
    ),
    "shiboken6": ("shiboken6/Shiboken.abi3.so", "shiboken6/libshiboken6.abi3.6.12.dylib"),
}
OFFICIAL_SPDX = {
    "7194fcf26f94c1ba47cf8ca2195591c9c5c7b87c7cf48d347ed1a62dacd1d0b6",
    "d7423a228abe35f5d5694d8e525a4e42a6d450a381619080090b061617e98398",
    "329b4e0a4caae4c9a14d1ba97005c925c6e1b49dbcbba57179e4dd09f1ddf13e",
}
MAX_WHEEL_BYTES = 1024 * 1024 * 1024
MAX_HEADER = 1024 * 1024


def require(condition, message):
    if not condition:
        raise ValueError(message)


def load_json(path):
    def unique_pairs(pairs):
        result = {}
        for key, value in pairs:
            require(key not in result, f"Duplicate JSON key: {key}")
            result[key] = value
        return result
    def invalid_constant(value):
        raise ValueError(f"Invalid JSON constant: {value}")
    require(path.is_file() and not path.is_symlink() and path.stat().st_size <= 4 * MAX_HEADER,
            f"JSON must be a bounded regular file: {path.name}")
    return json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique_pairs,
                      parse_constant=invalid_constant)


def digest(path):
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW), "rb") as source:
        require(stat.S_ISREG(os.fstat(source.fileno()).st_mode), f"Not a regular file: {path.name}")
        return hashlib.file_digest(source, "sha256").hexdigest()


def safe_relative(name):
    require(isinstance(name, str) and name and not any(unicodedata.category(c) in ("Cc", "Cf", "Cs") for c in name),
            f"Invalid relative path: {name!r}")
    require("\\" not in name and ":" not in name and not name.startswith("/"),
            f"Unsafe path: {name!r}")
    require(all(part not in ("", ".", "..") for part in name.split("/")),
            f"Unsafe path: {name!r}")
    return PurePosixPath(name)


def regular_under(root, name):
    relative = safe_relative(name)
    require(root.is_dir() and not root.is_symlink(), f"Not a plain directory: {root}")
    current = root
    for part in relative.parts:
        current = current / part
        require(not current.is_symlink(), f"Symlink rejected: {name}")
    require(current.is_file(), f"Missing regular file: {name}")
    return current


def inventory_results(root, entries, key):
    observed = []
    seen = set()
    for entry in entries:
        require(isinstance(entry, dict), "Invalid inventory entry")
        name, expected = entry[key], entry["sha256"]
        safe_relative(name)
        require(isinstance(expected, str), f"Invalid pinned SHA-256: {name}")
        require(name not in seen, f"Duplicate inventory path: {name}")
        seen.add(name)
        require(SHA256.fullmatch(expected), f"Invalid pinned SHA-256: {name}")
        try:
            result = digest(regular_under(root, name))
            require(result == expected, f"SHA-256 mismatch: {name}")
            observed.append({"path": name, "status": "VERIFIED_SHA256"})
        except (OSError, ValueError) as error:
            observed.append({"path": name, "status": "MISSING_OR_MISMATCH", "reason": str(error)})
    return observed


def unexpected_inventory(root, entries):
    require(root.is_dir() and not root.is_symlink(), "CAC root must be a plain directory")
    expected = {item["path"] for item in entries}
    expected_dirs = {parent.as_posix() for name in expected
                     for parent in PurePosixPath(name).parents if parent.as_posix() != "."}
    result = []
    for path in sorted(root.rglob("*")):
        name = path.relative_to(root).as_posix()
        allowed = (not path.is_symlink() and ((path.is_file() and name in expected)
                   or (path.is_dir() and name in expected_dirs)))
        if not allowed:
            result.append({"path": name, "status": "UNEXPECTED_PATH",
                           "reason": "CAC must be an exact exported snapshot without extra paths or symlinks"})
    return result


def source_preflight(archives, cac, snapshot, *, directory=HERE):
    mcs = load_json(directory / "lgpl-mcs-manifest.json")
    inputs = load_json(directory / "lgpl-sources.json")
    cac_manifest = load_json(directory / "lgpl-cac-manifest.json")
    require(all(isinstance(item, dict) for item in (mcs, inputs, cac_manifest)), "Invalid manifest root")
    require(type(mcs["schema_version"]) is int and type(cac_manifest["schema_version"]) is int
            and mcs["schema_version"] == cac_manifest["schema_version"] == 1, "Unsupported manifest version")
    require(isinstance(mcs["unresolved"], list) and all(isinstance(gap, dict) for gap in mcs["unresolved"]),
            "Invalid MCS gaps")
    require(mcs["scope"]["status"] == "incomplete" and mcs["unresolved"], "MCS gaps must remain explicit")
    require(len(mcs["archives"]) == len(inputs) == 7, "Seven pinned source inputs required")
    require({item["filename"]: {"url": item["url"], "sha256": item["sha256"]}
             for item in mcs["archives"]} == inputs, "MCS source inputs differ from pinned source manifest")
    selected = cac_manifest["snapshots"][snapshot]
    require(isinstance(selected["files"], list) and selected["files"], "Empty or invalid CAC inventory")
    require({"LICENSE", "main_qt.py", "app_version.py", "app_resources.py",
             ".python-version", "assets/app_icon.png", "assets/app_icon.icns",
             "packaging/macos/StorageCleaner.spec", "packaging/macos/build.sh",
             "packaging/macos/requirements.txt", "packaging/macos/verify_bundle.py",
             "packaging/macos/fetch_lgpl_sources.py", "packaging/macos/lgpl-sources.json"}
            <= {item["path"] for item in selected["files"]}, "CAC inventory misses required entry points")
    results = inventory_results(archives, mcs["archives"], "filename")
    results += inventory_results(cac, selected["files"], "path")
    if cac.is_dir() and not cac.is_symlink():
        results += unexpected_inventory(cac, selected["files"])
    return {"scope": "historical input preflight, not a complete MCS/CAC certification",
            "cac_revision": selected["revision"], "files": results,
            "inputs_verified": all(row["status"] == "VERIFIED_SHA256" for row in results),
            "release_ready": False, "unresolved": mcs["unresolved"]}


def official_lock(path):
    result = {}
    for match in re.finditer(r"(?m)^([A-Za-z0-9_-]+)==([^\s]+) \\\s*\n\s*--hash=sha256:([0-9a-f]{64})$", path.read_text()):
        name, version, sha = match.groups()
        name = name.lower().replace("_", "-")
        require(name not in result, f"Duplicate official lock entry: {name}")
        result[name] = (version, sha)
    require(set(result) == {"altgraph", "macholib", "packaging", "pyinstaller",
                            "pyinstaller-hooks-contrib", "pyside6-essentials", "setuptools",
                            "shiboken6"}, "Unexpected release dependency set")
    return result


def check_zip(archive, package, dist_info):
    members = {}
    normalized = set()
    prefixes = {}
    total = 0
    require(len(archive.infolist()) <= 50000, "Too many wheel members")
    for info in archive.infolist():
        name = info.filename
        require(name == info.orig_filename, "Truncated ZIP member name")
        safe_relative(name)
        require(name.split("/")[0] in (package, dist_info), f"Unexpected wheel root: {name}")
        key = unicodedata.normalize("NFC", name).casefold()
        require(key not in normalized, f"Duplicate/colliding wheel member: {name}")
        require(not info.is_dir() and stat.S_IFMT(info.external_attr >> 16) in (0, stat.S_IFREG),
                f"Non-regular wheel member: {name}")
        require(not info.flag_bits & 1, f"Encrypted wheel member: {name}")
        require(info.compress_type in (ZIP_STORED, ZIP_DEFLATED), f"Unsupported wheel compression: {name}")
        parts = name.split("/")
        for index in range(1, len(parts) + 1):
            prefix = "/".join(parts[:index])
            canonical = unicodedata.normalize("NFC", prefix).casefold()
            require(prefixes.setdefault(canonical, prefix) == prefix,
                    f"Case/Unicode alias or colliding wheel path: {name}")
        normalized.add(key)
        members[name] = info
        total += info.file_size
        require(total <= MAX_WHEEL_BYTES, "Wheel uncompressed size exceeds safety bound")
    for name in normalized:
        parts = name.split("/")
        require(not any("/".join(parts[:index]) in normalized for index in range(1, len(parts))),
                f"Wheel path is both file and directory: {name}")
    return members


def verify_record(archive, members, path):
    require(path in members, "Missing wheel RECORD")
    require(members[path].file_size <= MAX_HEADER * 4, "RECORD too large")
    seen = set()
    hashes = {}
    for row in csv.reader(io.StringIO(archive.read(path).decode("utf-8"), newline="")):
        require(len(row) == 3, "Invalid wheel RECORD row")
        name, encoded, size = row
        require(name in members and name not in seen, f"Invalid RECORD entry: {name}")
        seen.add(name)
        if name == path:
            require(not encoded and not size, "RECORD self entry must be unhashed")
            continue
        require(encoded.startswith("sha256=") and size.isdecimal(), f"Unhashed wheel member: {name}")
        require(int(size) == members[name].file_size, f"RECORD size mismatch: {name}")
        with archive.open(name) as source:
            sha = hashlib.file_digest(source, "sha256")
        expected = base64.urlsafe_b64encode(sha.digest()).decode().rstrip("=")
        require(encoded == "sha256=" + expected, f"RECORD hash mismatch: {name}")
        hashes[name] = sha.hexdigest()
    require(seen == set(members), "RECORD does not cover all wheel members")
    return hashes


def read_exact(stream, offset, size):
    stream.seek(offset)
    value = stream.read(size)
    require(len(value) == size, "Truncated Mach-O")
    return value


def arm64_target(stream, size, tag, target_macos=MINIMUM_MACOS):
    magic = read_exact(stream, 0, 4)
    offset, slice_size = 0, size
    if magic in (b"\xca\xfe\xba\xbe", b"\xca\xfe\xba\xbf"):
        fat64 = magic[-1] == 0xbf
        count = struct.unpack(">I", read_exact(stream, 4, 4))[0]
        require(0 < count <= 16, "Invalid Mach-O architecture count")
        entry = ">IIQQII" if fat64 else ">IIIII"
        width = struct.calcsize(entry)
        slices = []
        for index in range(count):
            cpu, subtype, start, length, align, *reserved = struct.unpack(
                entry, read_exact(stream, 8 + index * width, width))
            require(0 <= align <= 31 and start % (1 << align) == 0 and reserved in ([], [0]),
                    "Invalid Mach-O slice alignment")
            require(start >= 8 + count * width and length >= 32 and start + length <= size,
                    "Invalid Mach-O slice bounds")
            slices.append((cpu, start, length))
        arm = [(start, length) for cpu, start, length in slices if cpu == 0x0100000c]
        require(len(arm) == 1, "Missing or ambiguous ARM64 slice")
        require(len({cpu for cpu, _, _ in slices}) == len(slices), "Duplicate Mach-O CPU slices")
        ranges = sorted((start, start + length) for _, start, length in slices)
        require(all(a[1] <= b[0] for a, b in zip(ranges, ranges[1:])), "Overlapping Mach-O slices")
        if tag.endswith("universal2"):
            x86 = [(start, length) for cpu, start, length in slices if cpu == 0x01000007]
            require(len(x86) == 1, "universal2 wheel missing x86_64 slice")
            x86_header = read_exact(stream, x86[0][0], 8)
            require(struct.unpack("<II", x86_header) == (0xfeedfacf, 0x01000007),
                    "Universal2 x86_64 slice header mismatch")
        offset, slice_size = arm[0]
    else:
        require(not tag.endswith("universal2"), "universal2 wheel contains thin Mach-O carrier")
    header = read_exact(stream, offset, 32)
    magic, cpu, subtype, filetype, ncmds, command_size, *_ = struct.unpack("<8I", header)
    require(magic == 0xfeedfacf and cpu == 0x0100000c and subtype & 0xffffff == 0,
            "Expected standard little-endian ARM64 Mach-O")
    require(filetype in (6, 8) and 0 < ncmds <= 4096 and 8 <= command_size <= MAX_HEADER
            and 32 + command_size <= slice_size, "Invalid Mach-O header")
    commands = read_exact(stream, offset + 32, command_size)
    position, targets = 0, []
    for _ in range(ncmds):
        require(position + 8 <= len(commands), "Truncated load command")
        command, length = struct.unpack_from("<II", commands, position)
        require(length >= 8 and length % 8 == 0 and position + length <= len(commands), "Invalid load command size")
        if command == 0x32:
            require(length >= 24, "Invalid LC_BUILD_VERSION")
            target_platform, minimum, sdk, tool_count = struct.unpack_from("<4I", commands, position + 8)
            require(length == 24 + tool_count * 8, "Invalid LC_BUILD_VERSION tools")
            require(target_platform == 1, "Mach-O is not for macOS")
            targets.append(minimum)
        elif command == 0x24:
            require(length == 16, "Invalid LC_VERSION_MIN_MACOSX")
            targets.append(struct.unpack_from("<I", commands, position + 8)[0])
        position += length
    ceiling = target_macos[0] << 16 | target_macos[1] << 8 | target_macos[2]
    require(position == len(commands) and len(targets) == 1 and 0 < targets[0] <= ceiling,
            "Missing or incompatible macOS deployment target")
    return ".".join(str((targets[0] >> shift) & mask) for shift, mask in ((16, 65535), (8, 255), (0, 255)))


def metadata(archive, members, name):
    require(name in members and members[name].file_size <= MAX_HEADER, f"Missing/oversized metadata: {name}")
    parsed = BytesParser(policy=policy.default).parsebytes(archive.read(name))
    require(not parsed.defects, f"Malformed wheel metadata: {name}")
    return parsed


def macos_target(value):
    require(isinstance(value, str) and re.fullmatch(r"[0-9]{1,5}\.[0-9]{1,3}(?:\.[0-9]{1,3})?", value),
            "Target macOS must be MAJOR.MINOR[.PATCH]")
    parts = tuple(map(int, value.split(".")))
    parts += (0,) * (3 - len(parts))
    require(parts >= MINIMUM_MACOS and parts[0] <= 65535 and all(v <= 255 for v in parts[1:]),
            "User target must be at least macOS 26.0 and representable in Mach-O")
    return parts


def display_target(parts):
    return ".".join(str(part) for part in parts)


def normalize_version(version):
    require(isinstance(version, str) and LOCAL_VERSION.fullmatch(version.lower()),
            "This profile supports the original linked release 6.12.1 and local-version labels")
    return version.lower().replace("_", ".")


def check_python_requirement(value):
    # This preflight deliberately supports ordinary numeric range specifiers.
    # Pip still performs the final full PEP 440 dependency compatibility check.
    version = (3, 14, 11)
    for condition in value.replace(" ", "").split(","):
        match = re.fullmatch(r"(>=|<=|==|!=|<|>)([0-9]+(?:\.[0-9]+){0,2})(\.\*)?", condition)
        require(match is not None, "Unsupported Requires-Python specifier in this helper")
        operator, number, wildcard = match.groups()
        val = tuple(map(int, number.split(".")))
        if wildcard:
            require(operator in ("==", "!="), "Invalid Requires-Python wildcard")
            actual = version[:len(val)] == val
            accepted = actual if operator == "==" else not actual
        else:
            other = val + (0,) * (3 - len(val))
            accepted = {"<": version < other, ">": version > other, "<=": version <= other,
                        ">=": version >= other, "==": version == other, "!=": version != other}[operator]
        require(accepted, "Incompatible Requires-Python metadata")


def wheel_identity(path, package, target_macos):
    dist = package.replace("-", "_")
    parts = path.name.removesuffix(".whl").split("-")
    require(path.suffix == ".whl" and len(parts) in (5, 6) and parts[0].lower() == dist,
            f"Incompatible wheel filename: {path.name}")
    version = normalize_version(parts[1])
    if len(parts) == 6:
        require(re.fullmatch(r"[0-9][A-Za-z0-9_]*", parts[2]), "Invalid optional wheel build tag")
    tag = "-".join(parts[-3:])
    match = ABI_TAG.fullmatch(tag)
    require(match and (int(match[2]), int(match[3]), 0) <= target_macos, f"Incompatible wheel ABI/tag: {tag}")
    return version, tag, f"{parts[0]}-{parts[1]}.dist-info"


def check_wheel(path, package, expected_sha, release_sha, target_macos=MINIMUM_MACOS, *, installed=None, strict_installed=False):
    require(isinstance(expected_sha, str) and SHA256.fullmatch(expected_sha), f"Invalid user SHA: {package}")
    version, tag, dist_info = wheel_identity(path, package, target_macos)
    prefix = "PySide6" if package == "pyside6-essentials" else "shiboken6"
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW), "rb") as source:
        initial = os.fstat(source.fileno())
        require(stat.S_ISREG(initial.st_mode) and 0 < initial.st_size <= MAX_WHEEL_BYTES,
                "Wheel must be a bounded regular file")
        require(hashlib.file_digest(source, "sha256").hexdigest() == expected_sha,
                f"Wheel SHA-256 mismatch: {package}")
        source.seek(0)
        with ZipFile(source) as archive:
            members = check_zip(archive, prefix, dist_info)
            wheel = metadata(archive, members, dist_info + "/WHEEL")
            require(wheel.get_all("Tag") == [tag] and wheel.get_all("Wheel-Version") == ["1.0"]
                    and wheel.get_all("Root-Is-Purelib") == ["false"], "Inconsistent WHEEL metadata")
            meta = metadata(archive, members, dist_info + "/METADATA")
            names = meta.get_all("Name") or []
            versions = meta.get_all("Version") or []
            require(len(names) == len(versions) == 1 and names[0].lower().replace("_", "-") == package
                    and normalize_version(versions[0]) == version, "Inconsistent METADATA name/version")
            python_tags = meta.get_all("Requires-Python") or []
            require(len(python_tags) <= 1, "Ambiguous Requires-Python metadata")
            if python_tags:
                check_python_requirement(python_tags[0])
            deps = ["".join(item.split()).lower() for item in meta.get_all("Requires-Dist", [])]
            dependency = None
            if package == "pyside6-essentials":
                require(len(deps) == 1, "Unexpected wheel dependency metadata")
                match = re.fullmatch(r"shiboken6(?:==([^()]+)|\(==([^()]+)\))", deps[0])
                require(match is not None, "Expected exact Shiboken6 dependency")
                dependency = normalize_version(match[1] or match[2])
            else:
                require(not deps, "Unexpected Shiboken6 dependencies")
            hashes = verify_record(archive, members, dist_info + "/RECORD")
            if installed is not None:
                # pip rewrites RECORD; all original hashed wheel members must
                # still match exactly, before PyInstaller executes their code.
                for name, expected in hashes.items():
                    require(digest(regular_under(installed, name)) == expected,
                            f"Installed wheel member differs: {name}")
                if strict_installed:
                    expected_paths = {name for name in hashes if name.startswith(prefix + "/")}
                    expected_dirs = {parent.as_posix() for name in expected_paths
                                     for parent in PurePosixPath(name).parents}
                    for path in (installed / prefix).rglob("*"):
                        relative = path.relative_to(installed).as_posix()
                        require(not path.is_symlink() and ((path.is_file() and relative in expected_paths)
                                or (path.is_dir() and relative in expected_dirs)),
                                f"Unexpected installed wheel path: {relative}")
            carriers = []
            for name in CARRIERS[package]:
                require(name in members, f"Missing required native carrier: {name}")
                with archive.open(name) as stream:
                    target = arm64_target(stream, members[name].file_size, tag, target_macos)
                carriers.append({"path": name, "sha256": hashes[name], "arm64_min_macos": target})
            docs = [{"path": name, "sha256": sha, "matches_known_upstream": sha in OFFICIAL_SPDX}
                    for name, sha in sorted(hashes.items()) if name.lower().endswith(".spdx")]
        final = os.fstat(source.fileno())
        require((initial.st_size, initial.st_mtime_ns, initial.st_ctime_ns)
                == (final.st_size, final.st_mtime_ns, final.st_ctime_ns), "Wheel changed during verification")
    return {"package": package, "version": version, "requires_shiboken": dependency,
            "filename": path.name, "sha256": expected_sha, "label": "user-supplied",
            "matches_release_lock": expected_sha == release_sha, "required_carriers": carriers,
            "runtime_abi_compatibility": "UNVERIFIED", "spdx_documents_unverified_not_bundled": docs}


def verify_pair(checks):
    by_name = {item["package"]: item for item in checks}
    require(set(by_name) == set(CARRIERS), "Missing linked wheel pair")
    py, sh = by_name["pyside6-essentials"], by_name["shiboken6"]
    # A dependency pinned to the original release also accepts its PEP 440
    # local variants (pip checks the actual installed metadata).
    dependency = py["requires_shiboken"]
    require(dependency == sh["version"] or dependency == VERSION, "Incompatible Shiboken6 dependency")


def user_plan(wheelhouse, selection, *, release_lock=HERE / "requirements.txt",
              target_macos=MINIMUM_MACOS):
    locked = official_lock(release_lock)
    require(isinstance(selection, dict) and set(selection) == set(CARRIERS),
            "Select exactly PySide6 Essentials and Shiboken6")
    checks, planned = [], {}
    for package, description in sorted(selection.items()):
        require(isinstance(description, dict) and set(description) == {"filename", "sha256"},
                f"Invalid user wheel selection: {package}")
        filename = description["filename"]
        require(len(safe_relative(filename).parts) == 1, f"Wheel filename only: {filename}")
        path = regular_under(wheelhouse, filename)
        check = check_wheel(path, package, description["sha256"], locked[package][1], target_macos)
        checks.append(check)
        planned[package] = (check["version"], description["sha256"])
    verify_pair(checks)
    require(any(not item["matches_release_lock"] for item in checks), "No differing wheel bytes selected")
    tools = []
    for package, filename in sorted(TOOL_WHEEL_FILENAMES.items()):
        path = regular_under(wheelhouse, filename)
        version, expected = locked[package]
        require(digest(path) == expected, f"Pinned tooling wheel SHA-256 mismatch: {package}")
        tools.append({"package": package, "version": version, "filename": filename, "sha256": expected})
    lock = "".join(f"{name}=={version} " + chr(92) + "\n" + f"    --hash=sha256:{sha}\n"
                   for name, (version, sha) in sorted((locked | planned).items()))
    return lock, {"schema_version": 2, "profile": USER_PROFILE, "official_provenance": False,
                  "release_eligible": False, "wheel_validation": "static preflight only",
                  "target_macos": display_target(target_macos),
                  "wheel_lock_sha256": hashlib.sha256(lock.encode()).hexdigest(),
                  "wheels": checks, "tool_wheels": tools, "unresolved": [
                      "Verify wheel ABI, exported symbols, Qt private ABI and all load paths with actual runtime.",
                      "Differing ZIP bytes do not prove any native carrier changed; exercise modified QtCore.abi3.so.",
                      "Supplier SPDX is unverified reference input only, not included as current user attribution.",
                      "No installation, build, signature, runtime launch or source-completeness test performed."]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    source = sub.add_parser("verify-sources")
    source.add_argument("archives", type=Path)
    source.add_argument("cac", type=Path)
    source.add_argument("--snapshot", choices=("control", "preparation_base"), required=True)
    source.add_argument("--require-release-ready", action="store_true")
    wheel = sub.add_parser("prepare-user-lock")
    wheel.add_argument("wheelhouse", type=Path)
    wheel.add_argument("selection", type=Path)
    wheel.add_argument("output", type=Path)
    wheel.add_argument("--target-macos", default="26.0")
    args = parser.parse_args()
    try:
        if args.command == "verify-sources":
            report = source_preflight(args.archives, args.cac, args.snapshot)
            print(json.dumps(report, indent=2, ensure_ascii=False))
            return 0 if report["inputs_verified"] and not args.require_release_ready else 1
        require(not args.output.exists() and not args.output.is_symlink(), "Output already exists")
        require(digest(HERE / "requirements.txt") == OFFICIAL_LOCK_SHA256,
                "Official wheel-lock changed; this historical preparation profile must be reviewed")
        lock, report = user_plan(args.wheelhouse, load_json(args.selection),
                                 release_lock=HERE / "requirements.txt",
                                 target_macos=macos_target(args.target_macos))
        args.output.mkdir()
        (args.output / "user-wheel-lock.txt").write_text(lock, encoding="utf-8")
        (args.output / "user-provenance.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        print("Static preflight passed. User provenance only; no build or installation performed.")
        return 0
    except (OSError, ValueError, KeyError, TypeError, BadZipFile, struct.error, RuntimeError, OverflowError, csv.Error, RecursionError) as error:
        parser.exit(1, f"Preflight failed: {error}\n")


if __name__ == "__main__":
    raise SystemExit(main())
