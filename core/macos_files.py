import ctypes as c
import errno
import fcntl
import hashlib
import os
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from functools import lru_cache
from pathlib import Path

from core.errors import FileChangedError

ACL_TYPE_EXTENDED = 0x100
ACL_EXTENDED_DENY = 2
XATTR_SHOWCOMPRESSION = 0x20
RENAME_EXCL = 0x04
MNT_RDONLY = 0x0001
MNT_LOCAL = 0x1000
MNT_NOBROWSE = 0x00100000
MNT_IGNORE_OWNERSHIP = 0x00200000
F_GETPATH = 50
AT_FDCWD = -2
O_NOFOLLOW_ANY = 0x20000000
MAX_ATTRIBUTES = 1024 * 1024
ATTR_VOL_INFO = 0x80000000
ATTR_VOL_UUID = 0x00040000
IOPOL_TYPE_VFS_MATERIALIZE_DATALESS_FILES = 3
IOPOL_SCOPE_THREAD = 1
IOPOL_MATERIALIZE_DATALESS_FILES_OFF = 1


class StatFS(c.Structure):
    _fields_ = [
        ("block_size", c.c_uint32), ("io_size", c.c_int32),
        ("counts", c.c_uint64 * 5), ("fsid", c.c_int32 * 2),
        ("owner", c.c_uint32), ("kind", c.c_uint32), ("flags", c.c_uint32),
        ("subtype", c.c_uint32), ("name", c.c_char * 16),
        ("mount_on", c.c_char * 1024), ("mount_from", c.c_char * 1024),
        ("reserved", c.c_uint32 * 8),
    ]


class AttrList(c.Structure):
    _fields_ = [
        ("count", c.c_uint16), ("reserved", c.c_uint16), ("common", c.c_uint32),
        ("volume", c.c_uint32), ("directory", c.c_uint32), ("file", c.c_uint32),
        ("fork", c.c_uint32),
    ]


def _function(library, name, result, *arguments):
    function = getattr(library, name)
    function.restype = result
    function.argtypes = arguments
    return function


@lru_cache(maxsize=1)
def _system():
    if sys.platform != "darwin":
        raise FileChangedError("Очистка поддерживается в macOS")
    library = c.CDLL("/usr/lib/libSystem.B.dylib", use_errno=True)
    pointer = c.c_void_p
    integer = c.c_int
    string = c.c_char_p
    _function(library, "renameatx_np", integer, integer, string, integer, string, c.c_uint)
    _function(library, "fstatfs", integer, integer, c.POINTER(StatFS))
    _function(library, "getfsstat", integer, c.POINTER(StatFS), integer, integer)
    _function(library, "fgetattrlist", integer, integer, c.POINTER(AttrList), pointer, c.c_size_t, c.c_ulong)
    _function(library, "getiopolicy_np", integer, integer, integer)
    _function(library, "setiopolicy_np", integer, integer, integer, integer)
    _function(library, "acl_get_fd_np", pointer, integer, integer)
    _function(library, "acl_get_entry", integer, pointer, integer, c.POINTER(pointer))
    _function(library, "acl_get_tag_type", integer, pointer, c.POINTER(integer))
    _function(library, "acl_free", integer, pointer)
    _function(library, "flistxattr", c.c_ssize_t, integer, pointer, c.c_size_t, integer)
    _function(
        library, "fgetxattr", c.c_ssize_t,
        integer, string, pointer, c.c_size_t, c.c_uint32, integer,
    )
    return library


def _error() -> OSError:
    code = c.get_errno()
    return OSError(code, os.strerror(code))


@contextmanager
def without_materialization() -> Iterator[None]:
    if sys.platform != "darwin":
        yield
        return
    library = _system()
    policy_type = IOPOL_TYPE_VFS_MATERIALIZE_DATALESS_FILES
    scope = IOPOL_SCOPE_THREAD
    previous = library.getiopolicy_np(policy_type, scope)
    if previous < 0:
        raise _error()
    if library.setiopolicy_np(policy_type, scope, IOPOL_MATERIALIZE_DATALESS_FILES_OFF):
        raise _error()
    try:
        yield
    finally:
        if library.setiopolicy_np(policy_type, scope, previous):
            raise _error()


def mounted_filesystems() -> tuple[StatFS, ...]:
    getfsstat = _system().getfsstat
    no_wait = 2
    count = getfsstat(None, 0, no_wait)
    if count < 0:
        raise _error()
    for _ in range(3):
        buffer = (StatFS * (count + 16))()
        count = getfsstat(buffer, c.sizeof(buffer), no_wait)
        if count < 0:
            raise _error()
        if count < len(buffer):
            return tuple(buffer[:count])
        count = len(buffer)
    raise OSError("Список точек монтирования изменился. Повторите сканирование.")


def filesystem_status(descriptor: int) -> StatFS:
    status = StatFS()
    if _system().fstatfs(descriptor, c.byref(status)):
        raise _error()
    return status


def _volume_status(descriptor: int) -> StatFS:
    status = filesystem_status(descriptor)
    if (
        status.name != b"apfs" or not status.flags & MNT_LOCAL
        or status.flags & (MNT_RDONLY | MNT_IGNORE_OWNERSHIP)
    ):
        raise FileChangedError("Для очистки нужен локальный APFS-том с проверяемыми правами и записью")
    return status


def volume_identity(descriptor: int) -> tuple[int, int]:
    status = _volume_status(descriptor)
    return status.fsid[0], status.fsid[1]


def volume_mount_point(descriptor: int) -> Path:
    return Path(os.fsdecode(_volume_status(descriptor).mount_on))


def volume_uuid(descriptor: int) -> str:
    attributes = AttrList(count=5, volume=ATTR_VOL_INFO | ATTR_VOL_UUID)
    buffer = c.create_string_buffer(20)
    if _system().fgetattrlist(descriptor, c.byref(attributes), buffer, len(buffer), 0):
        raise _error()
    if int.from_bytes(buffer.raw[:4], sys.byteorder) != len(buffer) or not any(buffer.raw[4:]):
        raise FileChangedError("UUID тома не удалось проверить")
    return buffer.raw[4:].hex()


def acl_tags(descriptor: int) -> tuple[int, ...]:
    library = _system()
    acl = library.acl_get_fd_np(descriptor, ACL_TYPE_EXTENDED)
    if not acl:
        if c.get_errno() == errno.ENOENT:
            return ()
        raise _error()
    try:
        tags = []
        entry = c.c_void_p()
        position = 0
        while True:
            if library.acl_get_entry(acl, position, c.byref(entry)):
                if c.get_errno() == errno.EINVAL:
                    return tuple(tags)
                raise _error()
            tag = c.c_int()
            if library.acl_get_tag_type(entry, c.byref(tag)):
                raise _error()
            tags.append(tag.value)
            position = -1
    finally:
        library.acl_free(acl)


def _attribute_bytes(function, arguments: tuple, limit: int, trailing: tuple) -> bytes:
    size = function(*arguments, None, 0, *trailing)
    if size < 0:
        raise _error()
    if size > limit:
        raise FileChangedError("Слишком большой объём расширенных атрибутов")
    buffer = c.create_string_buffer(max(1, size))
    read = function(*arguments, buffer, len(buffer), *trailing)
    if read < 0:
        raise _error()
    if read != size:
        raise FileChangedError("Расширенные атрибуты изменились при чтении")
    return buffer.raw[:read]


def attribute_hashes(descriptor: int) -> tuple[tuple[bytes, str], ...]:
    library = _system()
    names = _attribute_bytes(
        library.flistxattr, (descriptor,), MAX_ATTRIBUTES, (XATTR_SHOWCOMPRESSION,),
    )
    remaining = MAX_ATTRIBUTES - len(names)
    hashes = []
    for name in sorted(filter(None, names.split(b"\0"))):
        if name.lower().startswith((b"com.apple.fileprovider", b"com.apple.icloud")):
            raise FileChangedError("Пропущен файл облачного провайдера")
        value = _attribute_bytes(
            library.fgetxattr, (descriptor, name), remaining, (0, XATTR_SHOWCOMPRESSION),
        )
        hashes.append((name, hashlib.sha256(value).hexdigest()))
        remaining -= len(value)
    return tuple(hashes)


@lru_cache(maxsize=1)
def _foundation():
    library = c.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
    pointer = c.c_void_p
    _function(
        library, "CFURLCreateFromFileSystemRepresentation", pointer,
        pointer, c.c_char_p, c.c_long, c.c_bool,
    )
    _function(
        library, "CFURLCopyResourcePropertyForKey", c.c_bool,
        pointer, pointer, c.POINTER(pointer), pointer,
    )
    _function(library, "CFRelease", None, pointer)
    return (
        library,
        pointer.in_dll(library, "kCFURLIsPackageKey"),
        pointer.in_dll(library, "kCFBooleanFalse").value,
    )


def require_plain_directory(path: Path) -> None:
    library, package_key, false_value = _foundation()
    raw = os.fsencode(path)
    url = library.CFURLCreateFromFileSystemRepresentation(None, raw, len(raw), True)
    if not url:
        raise FileChangedError("Тип папки не удалось проверить")
    value = c.c_void_p()
    try:
        if not library.CFURLCopyResourcePropertyForKey(url, package_key, c.byref(value), None):
            raise FileChangedError("Тип папки не удалось проверить")
        if value.value != false_value:
            raise FileChangedError("Пропущен пакет приложения или документа")
    finally:
        if value.value:
            library.CFRelease(value)
        library.CFRelease(url)


def rename_exclusive(source_fd: int, source: str, target_fd: int, target: str) -> None:
    if _system().renameatx_np(
        source_fd, os.fsencode(source), target_fd, os.fsencode(target), RENAME_EXCL,
    ):
        raise _error()


def directory_path(descriptor: int) -> Path:
    raw = fcntl.fcntl(descriptor, F_GETPATH, bytes(1024))
    return Path(os.fsdecode(raw.partition(b"\0")[0]))


def inode_path(descriptor: int) -> Path:
    expected = os.fstat(descriptor)
    alias = Path("/.vol") / str(expected.st_dev) / str(expected.st_ino)
    identity = alias.stat()
    if (identity.st_dev, identity.st_ino) != (expected.st_dev, expected.st_ino):
        raise FileChangedError("macOS не подтвердила привязку ссылки к inode")
    return alias


def sync_directory(descriptor: int) -> None:
    os.fsync(descriptor)
    fcntl.fcntl(descriptor, fcntl.F_FULLFSYNC)
