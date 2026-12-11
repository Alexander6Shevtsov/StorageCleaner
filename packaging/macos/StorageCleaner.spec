from importlib.metadata import distribution
from pathlib import Path
from runpy import run_path


macos_dir = Path(SPECPATH).resolve()
project_dir = macos_dir.parents[1]
version = run_path(str(project_dir / "app_version.py"))["__version__"]
assets = project_dir / "assets"
licenses = [
    (str(project_dir / "LICENSE"), "Licenses"),
    (str(project_dir / "docs" / "THIRD_PARTY_NOTICES.md"), "Licenses"),
    (str(project_dir / "docs" / "LGPL_RELINKING.md"), "Licenses"),
    (str(project_dir / "docs" / "LGPL_SOURCES.md"), "Licenses"),
    (str(macos_dir / "licenses"), "Licenses"),
    (str(macos_dir / "fetch_lgpl_sources.py"), "LGPLSources"),
    (str(macos_dir / "lgpl-sources.json"), "LGPLSources"),
]
for package in ("PySide6-Essentials", "shiboken6"):
    for file in distribution(package).files:
        if file.suffix == ".spdx" and "tools-essentials" not in file.name:
            licenses.append((str(file.locate()), "Licenses"))

analysis = Analysis(
    [str(project_dir / "main_qt.py")],
    pathex=[str(project_dir)],
    datas=[(str(assets / "app_icon.png"), "assets"), *licenses],
    excludes=["tkinter", "_tkinter"],
)

qt_dir = "PySide6/Qt/"
plugins = {
    qt_dir + "plugins/platforms/libqcocoa.dylib",
    qt_dir + "plugins/styles/libqmacstyle.dylib",
}
analysis.binaries = [
    item for item in analysis.binaries
    if not item[0].startswith(qt_dir + "plugins/") or item[0] in plugins
]
analysis.datas = [
    item for item in analysis.datas
    if not item[0].startswith(qt_dir + "translations/")
    or item[0] == qt_dir + "translations/qtbase_ru.qm"
]

archive = PYZ(analysis.pure)
executable = EXE(
    archive,
    analysis.scripts,
    exclude_binaries=True,
    name="StorageCleaner",
    console=False,
    upx=False,
    target_arch="arm64",
)
collection = COLLECT(
    executable,
    analysis.binaries,
    analysis.datas,
    upx=False,
    name="StorageCleaner",
)
application = BUNDLE(
    collection,
    name="StorageCleaner.app",
    icon=str(assets / "app_icon.icns"),
    bundle_identifier="io.github.alexander6shevtsov.StorageCleaner",
    version=version,
    info_plist={
        "CFBundleDisplayName": "StorageCleaner",
        "CFBundleName": "StorageCleaner",
        "CFBundleVersion": version,
        "LSApplicationCategoryType": "public.app-category.utilities",
        "LSMinimumSystemVersion": "26.0",
        "NSHighResolutionCapable": True,
    },
)
