"""Private user-relink launcher; only the separate user spec bundles this entry point."""
import atexit
import fcntl
import hashlib
import json
import os
import pwd
import re
import stat
import sys
from contextlib import ExitStack, contextmanager
from pathlib import Path

from core import macos_files

ROOT_NAME = "StorageCleaner-UserRelink"
PROVENANCE_NAME = "USER-RELINK-PROVENANCE.json"
MARKER_NAME = ".build-marker"
LEASE_NAME = ".entry-lease"
BUILD_ID = re.compile(r"[0-9a-f]{64}")
FINDER_ARG = re.compile(r"-psn_0_[0-9]+")
DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
FILE_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
MAX_PROVENANCE = 1024 * 1024
STATE_SUBDIRS = ("cache", "config", "data", "tmp")


def require(ok, message):
    if not ok:
        raise OSError(message)


def parse_startup_arguments(arguments):
    if arguments == ["--runtime-info"]:
        return True
    require(not arguments or (len(arguments) == 1 and FINDER_ARG.fullmatch(arguments[0])),
            "User-relink launcher accepts Finder startup or --runtime-info only; external state paths are forbidden")
    return False


def safe_env(environment, home, contents, *, state=None, builtin_hook=False):
    require(not environment.get("HOME") or environment["HOME"] == str(home),
            "HOME differs from the trusted account home")
    # PyInstaller's audited macOS PySide6 runtime hook sets these two bundle-local paths.
    qt = contents / "Frameworks/PySide6/Qt"
    qml = contents / "Resources/PySide6/Qt/qml"
    allowed = {"QT_PLUGIN_PATH": str(qt / "plugins"),
               "QML2_IMPORT_PATH": os.pathsep.join((str(qml), str(qt / "qml")))}
    private = private_env(state) if state is not None else {}
    for name, value in environment.items():
        key = name.upper()
        if key in allowed:
            require(builtin_hook and name == key and value == allowed[key], f"Unsafe override: {key}")
        elif key in private:
            require(name == key and value == private[key], f"Unsafe override: {key}")
        elif key.startswith(("QT_", "QML", "PYTHON", "DYLD_", "STORAGECLEANER_", "XDG_")) or key == "CFFIXED_USER_HOME":
            require(not value, f"Unsafe override: {key}")
    require(all(environment.get(key) == value for key, value in private.items()), "Private environment changed")
    if builtin_hook:
        require(all(environment.get(key) == value for key, value in allowed.items()), "Missing or unexpected bundled Qt runtime hook")


def private_directory(descriptor, *, strict):
    status = os.fstat(descriptor)
    require(stat.S_ISDIR(status.st_mode), "Expected directory")
    tags = macos_files.acl_tags(descriptor)
    if strict:
        require(status.st_uid == os.geteuid() and stat.S_IMODE(status.st_mode) == 0o700 and not tags,
                "User-relink directory requires owner-only 0700 and no ACL")
    else:
        require(status.st_uid in (0, os.geteuid())
                and (not status.st_mode & 0o022 or (status.st_uid == 0 and status.st_mode & stat.S_ISVTX))
                and all(tag == macos_files.ACL_EXTENDED_DENY for tag in tags),
                "Unsafe parent ownership, mode or ACL")
    return status


def private_file(descriptor):
    status = os.fstat(descriptor)
    require(stat.S_ISREG(status.st_mode) and status.st_uid == os.geteuid()
            and stat.S_IMODE(status.st_mode) == 0o600 and status.st_nlink == 1
            and not macos_files.acl_tags(descriptor), "Unsafe user-relink file")
    return status


def identity(status):
    return status.st_dev, status.st_ino


def check_named(parent, name, descriptor):
    require(identity(os.stat(name, dir_fd=parent, follow_symlinks=False)) == identity(os.fstat(descriptor)),
            "User-relink path identity changed")


def open_parent_chain(stack, path):
    require(path.is_absolute() and ".." not in path.parts, "Invalid account path")
    descriptor = os.open(path.anchor, DIR_FLAGS)
    stack.callback(os.close, descriptor)
    private_directory(descriptor, strict=False)
    links = []
    for name in path.parts[1:]:
        child = os.open(name, DIR_FLAGS, dir_fd=descriptor)
        stack.callback(os.close, child)
        private_directory(child, strict=False)
        check_named(descriptor, name, child)
        links.append((descriptor, name, child, False))
        descriptor = child
    return descriptor, links


def open_child(stack, parent, name, *, create, strict=True):
    created = False
    if create:
        try:
            os.mkdir(name, 0o700, dir_fd=parent)
            created = True
        except FileExistsError:
            pass
    descriptor = os.open(name, DIR_FLAGS, dir_fd=parent)
    stack.callback(os.close, descriptor)
    private_directory(descriptor, strict=strict)
    check_named(parent, name, descriptor)
    return descriptor, created


def load_json_bytes(data):
    def unique(pairs):
        result = {}
        for key, value in pairs:
            require(key not in result, "Duplicate provenance key")
            result[key] = value
        return result
    def invalid(_value):
        raise ValueError("Non-finite provenance value")
    return json.loads(data, object_pairs_hook=unique, parse_constant=invalid)


def read_provenance(contents):
    root = os.open(contents, DIR_FLAGS)
    with ExitStack() as stack:
        stack.callback(os.close, root)
        resources = os.open("Resources", DIR_FLAGS, dir_fd=root)
        stack.callback(os.close, resources)
        descriptor = os.open(PROVENANCE_NAME, FILE_FLAGS, dir_fd=resources)
        stack.callback(os.close, descriptor)
        status = os.fstat(descriptor)
        require(stat.S_ISREG(status.st_mode) and 0 < status.st_size <= MAX_PROVENANCE,
                "Missing or invalid bundled user provenance")
        with os.fdopen(os.dup(descriptor), "rb") as stream:
            data = stream.read(MAX_PROVENANCE + 1)
        require(len(data) == status.st_size and identity(os.fstat(descriptor)) == identity(status)
                and os.fstat(descriptor).st_mtime_ns == status.st_mtime_ns,
                "Bundled provenance changed")
        check_named(resources, PROVENANCE_NAME, descriptor)
        check_named(root, "Resources", resources)
    report = load_json_bytes(data)
    require(isinstance(report, dict) and report.get("profile") == "local-user-relink"
            and report.get("official_provenance") is False and report.get("release_eligible") is False
            and report.get("installed_wheel_members_verified") is True
            and isinstance(report.get("build_id"), str) and BUILD_ID.fullmatch(report["build_id"]),
            "Invalid bundled user-relink build identity")
    return report["build_id"], hashlib.sha256(data).hexdigest()


def write_marker(descriptor, contents):
    marker = os.open(MARKER_NAME, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600,
                     dir_fd=descriptor)
    with os.fdopen(marker, "wb") as stream:
        private_file(stream.fileno())
        stream.write(contents)
        stream.flush()
        os.fsync(stream.fileno())


def validate_marker(descriptor, contents):
    marker = os.open(MARKER_NAME, FILE_FLAGS, dir_fd=descriptor)
    with os.fdopen(marker, "rb") as stream:
        private_file(stream.fileno())
        require(stream.read(len(contents) + 1) == contents, "Build marker missing or changed")
        check_named(descriptor, MARKER_NAME, stream.fileno())


def check_tree(descriptor, device, budget, depth=0):
    require(depth <= 32, "User-relink state tree too deep")
    for name in os.listdir(descriptor):
        budget[0] -= 1
        require(budget[0] >= 0, "User-relink state inventory too large")
        status = os.stat(name, dir_fd=descriptor, follow_symlinks=False)
        require(status.st_dev == device, "State crosses a filesystem boundary")
        if stat.S_ISDIR(status.st_mode):
            child = os.open(name, DIR_FLAGS, dir_fd=descriptor)
            try:
                require(private_directory(child, strict=True).st_dev == device, "State directory crosses filesystem")
                check_named(descriptor, name, child)
                check_tree(child, device, budget, depth + 1)
            finally:
                os.close(child)
        else:
            require(stat.S_ISREG(status.st_mode), "Symlink or special file in isolated state")
            child = os.open(name, FILE_FLAGS, dir_fd=descriptor)
            try:
                require(private_file(child).st_dev == device, "State file crosses filesystem")
                check_named(descriptor, name, child)
            finally:
                os.close(child)


@contextmanager
def isolated_state(home, build_id, provenance_sha):
    require(BUILD_ID.fullmatch(build_id) and BUILD_ID.fullmatch(provenance_sha), "Invalid build identity")
    contents = (build_id + "\n" + provenance_sha + "\n").encode()
    parent_path = home / "Library/Application Support"
    state_path = parent_path / ROOT_NAME / build_id
    with ExitStack() as stack:
        parent, links = open_parent_chain(stack, parent_path)
        root, _ = open_child(stack, parent, ROOT_NAME, create=True)
        links.append((parent, ROOT_NAME, root, True))
        state, created = open_child(stack, root, build_id, create=True)
        links.append((root, build_id, state, True))
        # Also rejects non-APFS, networking, readonly and ignored-ownership volumes.
        require(macos_files.volume_identity(root) == macos_files.volume_identity(state)
                and os.fstat(root).st_dev == os.fstat(parent).st_dev == os.fstat(state).st_dev,
                "User-relink state crosses a filesystem boundary")
        if created:
            write_marker(state, contents)
        validate_marker(state, contents)
        flags = os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK
        if created:
            flags |= os.O_CREAT | os.O_EXCL
        lease = os.open(LEASE_NAME, flags, 0o600, dir_fd=state)
        stack.callback(os.close, lease)
        private_file(lease)
        fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
        check_named(state, LEASE_NAME, lease)
        check_tree(state, os.fstat(state).st_dev, [100000])
        for name in STATE_SUBDIRS:
            child, _ = open_child(stack, state, name, create=True)
            links.append((state, name, child, True))

        def recheck():
            for parent_fd, name, descriptor, strict in links:
                private_directory(descriptor, strict=strict)
                check_named(parent_fd, name, descriptor)
            validate_marker(state, contents)
            require(macos_files.volume_identity(root) == macos_files.volume_identity(state),
                    "User-relink state volume changed")
            private_file(lease)
            check_named(state, LEASE_NAME, lease)
            check_tree(state, os.fstat(state).st_dev, [100000])

        recheck()
        yield state_path, recheck, state


def private_env(state_path):
    return {key: str(state_path / subdir) for key, subdir in
            (("XDG_CACHE_HOME", "cache"), ("XDG_CONFIG_HOME", "config"),
             ("XDG_DATA_HOME", "data"), ("XDG_STATE_HOME", "data"),
             ("TMPDIR", "tmp"), ("TEMP", "tmp"), ("TMP", "tmp"))}


def apply_private_environment(state_path, descriptor):
    os.environ.update(private_env(state_path))
    # Do not fake HOME: official Trash semantics depend on the real user home.
    os.fchdir(descriptor)


def configure_qt(state_path):
    from PySide6.QtCore import QCoreApplication, QSettings, Qt
    require(QCoreApplication.instance() is None, "Application initialized before isolated Qt setup")
    QCoreApplication.setAttribute(Qt.ApplicationAttribute.AA_DontUseNativeDialogs, True)
    QSettings.setDefaultFormat(QSettings.Format.IniFormat)
    for scope in (QSettings.Scope.UserScope, QSettings.Scope.SystemScope):
        QSettings.setPath(QSettings.Format.IniFormat, scope, str(state_path / "config"))


@contextmanager
def prepare_launch(arguments, home, contents):
    runtime_info = parse_startup_arguments(arguments)
    safe_env(os.environ, home, contents)
    build_id, provenance_sha = read_provenance(contents)
    if runtime_info:
        yield (tuple(arguments), home, contents, None, None)
        return
    old_mask = os.umask(0o077)
    try:
        with isolated_state(home, build_id, provenance_sha) as (state_path, recheck, descriptor):
            recheck()
            apply_private_environment(state_path, descriptor)
            recheck()
            yield (tuple(arguments), home, contents, state_path, recheck)
    finally:
        os.umask(old_mask)


def complete_launch(prepared, arguments, *, launch, setup_qt=configure_qt, builtin_hook=True):
    initial, home, contents, state_path, recheck = prepared
    require(tuple(arguments) == initial, "Startup arguments changed after isolation")
    safe_env(os.environ, home, contents, state=state_path, builtin_hook=builtin_hook)
    if state_path is None:
        return launch(["--runtime-info"])
    recheck()
    require(Path.cwd() == state_path, "User-relink working directory changed")
    setup_qt(state_path)
    recheck()
    require(Path.cwd() == state_path, "User-relink working directory changed")
    return launch(["--state-dir", str(state_path)])


def run_user(arguments, home, contents, *, launch, setup_qt=configure_qt):
    """Pure synthetic QA entry; production must use the earlier custom runtime hook."""
    with prepare_launch(arguments, home, contents) as prepared:
        return complete_launch(prepared, arguments, launch=launch, setup_qt=setup_qt, builtin_hook=False)


def frozen_context():
    require(sys.platform == "darwin" and getattr(sys, "frozen", False), "User-relink launcher requires its own bundle")
    executable = Path(sys.executable)
    require(executable.is_absolute() and executable.parent.name == "MacOS" and executable.parent.parent.name == "Contents",
            "Unexpected user-relink bundle layout")
    return Path(pwd.getpwuid(os.geteuid()).pw_dir), executable.parent.parent


_bootstrap = None


def close_bootstrap():
    global _bootstrap
    if _bootstrap is not None:
        manager, _ = _bootstrap
        _bootstrap = None
        manager.__exit__(None, None, None)


def establish_before_qt():
    """Called exclusively by the first user-only PyInstaller runtime hook."""
    global _bootstrap
    require(_bootstrap is None, "Duplicate user-relink bootstrap")
    require(not any(name == "PySide6" or name.startswith("PySide6.") or name == "shiboken6"
                    or name.startswith("shiboken6.") for name in sys.modules),
            "Qt bindings were imported before user-relink isolation")
    home, contents = frozen_context()
    manager = prepare_launch(sys.argv[1:], home, contents)
    prepared = manager.__enter__()
    _bootstrap = (manager, prepared)
    atexit.register(close_bootstrap)


def launch_application(arguments):
    sys.argv = [sys.argv[0], *arguments]
    from main_qt import main
    return main()


def main():
    try:
        home, contents = frozen_context()
        require(_bootstrap is not None, "Missing pre-Qt user-relink runtime hook")
        _, prepared = _bootstrap
        require(prepared[1:3] == (home, contents), "User-relink bundle context changed")
        return complete_launch(prepared, sys.argv[1:], launch=launch_application)
    except (OSError, ValueError, RuntimeError, KeyError) as error:
        print(f"User-relink startup refused: {error}", file=sys.stderr)
        return 2
    finally:
        close_bootstrap()


if __name__ == "__main__":
    # PyInstaller executes the entry script as __main__. Reuse the same
    # imported module singleton initialized by the earlier custom hook.
    from user_relink_entry import main
    raise SystemExit(main())
