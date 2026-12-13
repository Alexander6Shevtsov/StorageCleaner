import sys
from pathlib import Path

from PySide6.QtCore import QFile


def supports_trash() -> bool:
    return sys.platform == "darwin" and QFile.supportsMoveToTrash()


def move_to_system_trash(path: Path) -> Path | None:
    if not supports_trash():
        raise OSError("Системная корзина недоступна")
    source = QFile(str(path))
    if not source.moveToTrash():
        raise OSError("Системная корзина отказала в переносе. " + source.errorString())
    destination = source.fileName()
    return Path(destination) if destination else None
