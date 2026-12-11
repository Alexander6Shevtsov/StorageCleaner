#!/bin/bash
set -euo pipefail

output_dir="${1:?Pass the directory containing StorageCleaner.app}"
app="$output_dir/StorageCleaner.app"
version="$(plutil -extract CFBundleShortVersionString raw -o - "$app/Contents/Info.plist")"
if [[ ! "$version" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
    echo "Unexpected bundle version: $version" >&2
    exit 1
fi
dmg="StorageCleaner-$version-arm64.dmg"
for path in "$output_dir/$dmg" "$output_dir/$dmg.sha256"; do
    if [[ -e "$path" || -L "$path" ]]; then
        echo "Output already exists: $path" >&2
        exit 1
    fi
done

codesign --verify --deep --strict "$app"
work_dir="$(mktemp -d "${TMPDIR:-/tmp}/storagecleaner-image.XXXXXXXX")"
trap 'rm -rf "$work_dir"' EXIT

mkdir "$work_dir/staging"
ditto "$app" "$work_dir/staging/StorageCleaner.app"
ln -s /Applications "$work_dir/staging/Applications"
hdiutil create -srcfolder "$work_dir/staging" -volname StorageCleaner \
    -fs HFS+ -format UDZO "$work_dir/$dmg"
hdiutil verify "$work_dir/$dmg"
(
    cd "$work_dir"
    shasum -a 256 "$dmg" > "$dmg.sha256"
)

mv "$work_dir/$dmg" "$work_dir/$dmg.sha256" "$output_dir/"
du -sh "$app" "$output_dir/$dmg"
cat "$output_dir/$dmg.sha256"
