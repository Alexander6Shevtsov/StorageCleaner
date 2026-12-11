import sys
from pathlib import Path


def bundle_resources() -> Path | None:
    executable_dir = Path(sys.executable).absolute().parent
    contents_dir = executable_dir.parent
    if executable_dir.name == "MacOS" and contents_dir.name == "Contents":
        return contents_dir / "Resources"
    return None


def app_icon_path() -> Path | None:
    resources = bundle_resources()
    if resources is not None:
        bundled_icon = resources / "assets" / "app_icon.png"
        if bundled_icon.is_file():
            return bundled_icon

    source_icon = Path(__file__).resolve().parent / "assets" / "app_icon.png"
    return source_icon if source_icon.is_file() else None


def license_documents() -> list[Path]:
    resources = bundle_resources()
    if resources is not None:
        return sorted(
            (path for path in (resources / "Licenses").glob("*") if path.is_file()),
            key=lambda path: path.name.casefold(),
        )

    project = Path(__file__).resolve().parent
    names = ("THIRD_PARTY_NOTICES.md", "LGPL_RELINKING.md", "LGPL_SOURCES.md")
    documents = [project / "LICENSE", *(project / "docs" / name for name in names)]
    documents.extend((project / "packaging/macos/licenses").glob("*"))
    return sorted(
        (path for path in documents if path.is_file()),
        key=lambda path: path.name.casefold(),
    )
