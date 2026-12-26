import json
import os
import re
from pathlib import Path
from runpy import run_path


macos_dir = Path(SPECPATH).resolve()
project_dir = macos_dir.parents[1]
version = run_path(str(project_dir / "app_version.py"))["__version__"]
assets = project_dir / "assets"
provenance = Path(os.environ["STORAGECLEANER_USER_PROVENANCE"])
plan = json.loads(provenance.read_text(encoding="utf-8"))
if (plan.get("profile") != "local-user-relink" or plan.get("official_provenance") is not False
        or plan.get("release_eligible") is not False or plan.get("installed_wheel_members_verified") is not True
        or not isinstance(plan.get("build_id"), str) or not re.fullmatch(r"[0-9a-f]{64}", plan["build_id"])):
    raise ValueError("Run the separate user-relink build helper with a verified user plan.")
notices = provenance.with_name("THIRD_PARTY_NOTICES.md")
licenses = [
    (str(project_dir / "LICENSE"), "Licenses"),
    (str(notices), "Licenses"),
    (str(project_dir / "docs" / "LGPL_RELINKING.md"), "Licenses"),
    (str(project_dir / "docs" / "LGPL_SOURCES.md"), "Licenses"),
    (str(project_dir / "docs" / "LGPL_USER_REBUILD.md"), "Licenses"),
    (str(project_dir / "docs" / "LGPL_USER_REBUILD.en.md"), "Licenses"),
    (str(macos_dir / "licenses"), "Licenses"),
    (str(macos_dir / "fetch_lgpl_sources.py"), "LGPLSources"),
    (str(macos_dir / "lgpl-sources.json"), "LGPLSources"),
    (str(provenance.with_name("UPSTREAM_REFERENCE_THIRD_PARTY_NOTICES.md")), "Licenses"),
    (str(provenance), "."),
]
analysis = Analysis(
    [str(macos_dir / "user_relink_entry.py")],
    pathex=[str(project_dir), str(macos_dir)],
    hiddenimports=["user_relink_entry"],
    runtime_hooks=[str(macos_dir / "user_relink_bootstrap.py")],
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
    if (not item[0].startswith(qt_dir + "plugins/") or item[0] in plugins)
    and Path(item[0]).suffix.lower() != ".spdx"
]
analysis.datas = [
    item for item in analysis.datas
    if (not item[0].startswith(qt_dir + "translations/")
        or item[0] == qt_dir + "translations/qtbase_ru.qm")
    and Path(item[0]).suffix.lower() != ".spdx"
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
    codesign_identity=None,
    entitlements_file=None,
)
collection = COLLECT(
    executable,
    analysis.binaries,
    analysis.datas,
    upx=False,
    name="StorageCleaner-user",
)
application = BUNDLE(
    collection,
    name="StorageCleaner-user.app",
    icon=str(assets / "app_icon.icns"),
    bundle_identifier="io.github.alexander6shevtsov.StorageCleaner.UserRelink",
    version=version,
    info_plist={
        "CFBundleDisplayName": "StorageCleaner (User Rebuild)",
        "CFBundleName": "StorageCleaner",
        "CFBundleVersion": version,
        "LSApplicationCategoryType": "public.app-category.utilities",
        "LSMinimumSystemVersion": plan["target_macos"],
        "NSHighResolutionCapable": True,
    },
)
