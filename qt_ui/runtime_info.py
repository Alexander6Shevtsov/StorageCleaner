import json
import platform
import ssl
import sys
from compression import zstd

import PySide6
import shiboken6
from PySide6.QtCore import qVersion


def runtime_info() -> dict[str, str | bool]:
    return {
        "frozen": bool(getattr(sys, "frozen", False)),
        "architecture": platform.machine(),
        "cpython": platform.python_version(),
        "openssl": ssl.OPENSSL_VERSION.split()[1],
        "qt": qVersion(),
        "pyside": PySide6.__version__,
        "shiboken": shiboken6.__version__,
        "zstd": ".".join(map(str, zstd.zstd_version_info)),
    }


def print_runtime_info() -> int:
    print(json.dumps(runtime_info(), sort_keys=True), flush=True)
    return 0
