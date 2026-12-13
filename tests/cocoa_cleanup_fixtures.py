import os
import zipfile
from pathlib import Path
from uuid import uuid4

from PySide6.QtCore import QBuffer, QIODevice
from PySide6.QtGui import QColor, QImage


def create_fixture(root: Path, *, token: str | None = None) -> tuple[Path, ...]:
    root.mkdir(exist_ok=True)
    prefix = "cleanup-qa-" + (token or uuid4().hex[:8])
    image = QImage(32, 24, QImage.Format.Format_RGB32)
    image.fill(QColor("#3262d2"))
    buffer = QBuffer()
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    if not image.save(buffer, "JPEG"):
        raise RuntimeError("Qt JPEG encoder unavailable")
    jpg = bytes(buffer.data())
    zip_sample = root / f"{prefix}-ZIP-01.zip"
    with zipfile.ZipFile(zip_sample, "x", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("payload.txt", f"Artificial acceptance fixture {prefix}")
    data = zip_sample.read_bytes()
    paths = [zip_sample]
    for family, suffix, count, payload in (("ZIP", "zip", 3, data), ("JPG", "jpg", 5, jpg)):
        for position in range(1, count + 1):
            path = root / f"{prefix}-{family}-{position:02}.{suffix}"
            if path != zip_sample:
                path.write_bytes(payload)
                paths.append(path)
            os.utime(path, (1700000000 + position, 1700000000 + position))
    for position in range(3):
        path = root / f"{prefix}-unique-{position:02}.txt"
        path.write_text(f"Unique synthetic data {prefix} {position}", encoding="utf-8")
        paths.append(path)
    return tuple(sorted(paths))
