#!/bin/bash
set -euo pipefail

project_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd -P)"
output_dir="${1:?Pass the directory containing the built app and DMG}"
config="$project_dir/packaging/macos"
python="$project_dir/.venv-macos/bin/python"
app="$output_dir/StorageCleaner.app"
version="$(plutil -extract CFBundleShortVersionString raw -o - "$app/Contents/Info.plist")"
if [[ ! "$version" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
    echo "Unexpected bundle version: $version" >&2
    exit 1
fi
dmg="$output_dir/StorageCleaner-$version-arm64.dmg"
sbom="$output_dir/StorageCleaner-$version-arm64.cdx.json"
if [[ -e "$sbom" || -L "$sbom" ]]; then
    echo "Output already exists: $sbom" >&2
    exit 1
fi
mount_dir="$(mktemp -d "${TMPDIR:-/tmp}/storagecleaner-audit.XXXXXXXX")"
attached=0
cleanup() {
    if [[ "$attached" == 1 ]]; then
        hdiutil detach "$mount_dir" || return 1
    fi
    rmdir "$mount_dir"
}
trap cleanup EXIT
hdiutil attach -readonly -nobrowse -mountpoint "$mount_dir" "$dmg"
attached=1
mounted="$mount_dir/StorageCleaner.app"
codesign --verify --deep --strict --verbose=1 "$mounted"
"$python" -IB "$config/verify_bundle.py" "$mounted" "$version"
"$python" -B "$config/verify_runtime.py" "$mounted"
"$python" -B "$config/generate_sbom.py" "$mounted" "$dmg" "$sbom" --reference-app "$app"
"$python" -B - "$sbom" "$dmg" <<'PY'
import hashlib
import json
import sys
from pathlib import Path

sbom = Path(sys.argv[1])
dmg = Path(sys.argv[2])
document = json.loads(sbom.read_text())
root = document["metadata"]["component"]
components = root["components"]
files = [entry for entry in components if entry["bom-ref"].startswith("file:")]
libraries = [entry for entry in components if entry["type"] == "library"]
images = [entry for entry in components if entry["bom-ref"] == "disk-image"]
with dmg.open("rb") as stream:
    image_hash = hashlib.file_digest(stream, "sha256").hexdigest()
if len(images) != 1 or images[0]["hashes"] != [{"alg": "SHA-256", "content": image_hash}]:
    raise SystemExit("SBOM disk image SHA-256 mismatch")
if not files or not libraries:
    raise SystemExit("SBOM inventory is incomplete")
references = [entry["bom-ref"] for entry in components]
if len(references) != len(set(references)):
    raise SystemExit("Duplicate top-level SBOM component references")
machos = [
    entry for entry in files
    if any(prop["name"] == "storagecleaner:macho:architecture"
           for prop in entry.get("properties", ()))
]
if not machos:
    raise SystemExit("SBOM contains no Mach-O records")
print(json.dumps({
    "bom_format": document["bomFormat"],
    "spec_version": document["specVersion"],
    "composition": document["compositions"],
    "file_and_symlink_records": len(files),
    "mach_o_records": len(machos),
    "identified_library_records": len(libraries),
    "declared_libraries": {entry["bom-ref"]: entry["version"] for entry in libraries},
    "dmg_sha256": image_hash,
    "sbom_sha256": hashlib.sha256(sbom.read_bytes()).hexdigest(),
}, ensure_ascii=False))
for entry in machos:
    if any(token in entry["name"].casefold()
           for token in ("qtnetwork", "libcrypto", "libssl", "brotli", "python.framework")):
        print(json.dumps({"observed_macho": entry["name"],
                          "sha256": entry["hashes"][0]["content"],
                          "load_commands": entry.get("properties", [])}, ensure_ascii=False))
PY
echo "SBOM and mounted image verified on runner; no binary artifacts uploaded."
