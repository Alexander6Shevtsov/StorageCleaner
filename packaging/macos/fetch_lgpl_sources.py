import argparse
import hashlib
import json
import shutil
import tempfile
from pathlib import Path
from urllib.request import urlopen


def verify_archive(path: Path, expected: str) -> None:
    with path.open("rb") as stream:
        actual = hashlib.file_digest(stream, "sha256").hexdigest()
    if actual != expected:
        raise ValueError(f"{path.name}: expected SHA-256 {expected}, found {actual}")


def fetch_archive(destination: Path, url: str, sha256: str) -> None:
    if destination.exists():
        verify_archive(destination, sha256)
        return
    with tempfile.TemporaryDirectory(dir=destination.parent) as staging:
        partial = Path(staging) / destination.name
        with urlopen(url, timeout=60) as response, partial.open("wb") as stream:
            shutil.copyfileobj(response, stream)
        verify_archive(partial, sha256)
        try:
            destination.hardlink_to(partial)
        except FileExistsError:
            pass
    verify_archive(destination, sha256)


def main() -> None:
    parser = argparse.ArgumentParser(description="Fetch and verify Qt, Qt for Python, NumPy and PSL sources.")
    parser.add_argument("destination", type=Path)
    parser.add_argument("--verify-only", action="store_true")
    args = parser.parse_args()
    manifest = json.loads(Path(__file__).with_name("lgpl-sources.json").read_text(encoding="utf-8"))
    try:
        if not args.verify_only:
            args.destination.mkdir(parents=True, exist_ok=True)
        for name, metadata in manifest.items():
            path = args.destination / name
            if args.verify_only:
                verify_archive(path, metadata["sha256"])
            else:
                fetch_archive(path, **metadata)
            print(f"{name}: verified SHA-256")
    except (OSError, ValueError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
