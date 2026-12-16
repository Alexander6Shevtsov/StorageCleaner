#!/bin/bash
set -euo pipefail

project_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd -P)"
output_dir="${1:-$project_dir/dist/macos}"
python="$project_dir/.venv-macos/bin/python"
config="$project_dir/packaging/macos"

if [[ -e "$output_dir" || -L "$output_dir" ]]; then
    echo "Output already exists: $output_dir" >&2
    exit 1
fi

if [[ ! -x "$python" ]]; then
    echo "Create .venv-macos as described in docs/MACOS_BUILD.md." >&2
    exit 1
fi

unset PYTHONHOME PYTHONPATH __PYVENV_LAUNCHER__
export PYTHONHASHSEED=0
export PYINSTALLER_CONFIG_DIR
work_dir="$(mktemp -d "${TMPDIR:-/tmp}/storagecleaner-build.XXXXXXXX")"
trap 'rm -rf "$work_dir"' EXIT
PYINSTALLER_CONFIG_DIR="$work_dir/cache"

version="$("$python" -B "$project_dir/app_version.py")"
"$python" -B - "$config/requirements.txt" <<'PY'
import importlib.metadata
import platform
import ssl
import sys
from compression import zstd
from pathlib import Path

if (sys.platform, platform.machine(), sys.version_info[:3]) != ("darwin", "arm64", (3, 14, 11)):
    sys.exit("The release build requires native CPython 3.14.11 on Apple Silicon.")
if ssl.OPENSSL_VERSION_NUMBER != 0x305000A0:
    sys.exit(f"The release build requires OpenSSL 3.5.10; found {ssl.OPENSSL_VERSION}.")
if zstd.zstd_version_info != (1, 6, 0):
    sys.exit(f"The release build requires Zstandard 1.6.0; found {zstd.zstd_version_info}.")
print(f"Build runtime: CPython {platform.python_version()}, {ssl.OPENSSL_VERSION}, Zstandard 1.6.0")

for line in Path(sys.argv[1]).read_text().splitlines():
    if "==" not in line:
        continue
    name, expected = line.split()[0].split("==")
    try:
        installed = importlib.metadata.version(name)
    except importlib.metadata.PackageNotFoundError:
        sys.exit(f"Missing build dependency: {name}=={expected}")
    if installed != expected:
        sys.exit(f"{name}: expected {expected}, found {installed}")
PY
"$python" -B -m pip check

"$python" -B -m PyInstaller --noconfirm --clean \
    --distpath "$work_dir/frozen" --workpath "$work_dir/analysis" \
    "$config/StorageCleaner.spec"

app="$work_dir/frozen/StorageCleaner.app"
codesign --verify --deep --strict --verbose=1 "$app"
"$python" -IB "$config/verify_bundle.py" "$app" "$version"

mkdir -p "$(dirname "$output_dir")"
mkdir "$output_dir"
mv "$app" "$output_dir/"
bash "$config/create_dmg.sh" "$output_dir"
