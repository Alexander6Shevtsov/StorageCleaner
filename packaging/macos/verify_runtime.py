import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path


EXPECTED_RUNTIME = {
    "frozen": True,
    "architecture": "arm64",
    "cpython": "3.14.11",
    "openssl": "3.5.10",
    "qt": "6.12.1",
    "pyside": "6.12.1",
    "shiboken": "6.12.1",
    "zstd": "1.5.7",
}


def validate_runtime(observed: dict) -> None:
    if not isinstance(observed, dict):
        raise ValueError("Runtime report must be a JSON object")
    for name, expected in EXPECTED_RUNTIME.items():
        actual = observed.get(name)
        if type(actual) is not type(expected) or actual != expected:
            raise ValueError(f"{name}: expected {expected!r}, observed {actual!r}")


def verify_runtime(app: Path) -> None:
    executable = app.resolve(strict=True) / "Contents/MacOS/StorageCleaner"
    with tempfile.TemporaryDirectory(prefix="storagecleaner-runtime-") as directory:
        environment = {
            "PATH": "/usr/bin:/bin:/usr/sbin:/sbin",
            "HOME": directory,
            "TMPDIR": directory,
            "LANG": "en_US.UTF-8",
        }
        result = subprocess.run(
            [str(executable), "--runtime-info"], cwd=directory,
            env=environment, capture_output=True, text=True, timeout=30, check=True,
        )
        observed = json.loads(result.stdout)
        validate_runtime(observed)
        if os.listdir(directory):
            raise ValueError("Runtime probe created unexpected files in its private directory")
    print("Frozen runtime versions verified: " + json.dumps(observed, sort_keys=True))


if __name__ == "__main__":
    verify_runtime(Path(sys.argv[1]))
