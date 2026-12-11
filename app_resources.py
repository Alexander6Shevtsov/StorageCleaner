import sys
from pathlib import Path


def app_icon_path() -> Path | None:
    executable_dir = Path(sys.executable).absolute().parent
    contents_dir = executable_dir.parent
    if executable_dir.name == "MacOS" and contents_dir.name == "Contents":
        bundled_icon = contents_dir / "Resources" / "assets" / "app_icon.png"
        if bundled_icon.is_file():
            return bundled_icon

    source_icon = Path(__file__).resolve().parent / "assets" / "app_icon.png"
    return source_icon if source_icon.is_file() else None
