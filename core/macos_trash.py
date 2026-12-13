import ctypes as c
import os
from collections.abc import Callable
from functools import lru_cache
from pathlib import Path
from unicodedata import normalize

from core.errors import FileChangedError
from core.macos_files import _foundation, _function, directory_path, inode_path


@lru_cache(maxsize=1)
def _trash_api():
    foundation = c.CDLL("/System/Library/Frameworks/Foundation.framework/Foundation")
    objc = c.CDLL("/usr/lib/libobjc.A.dylib")
    core, _, _ = _foundation()
    pointer = c.c_void_p
    _function(core, "CFURLCreateFileReferenceURL", pointer, pointer, pointer, pointer)
    _function(core, "CFURLCreateFilePathURL", pointer, pointer, pointer, pointer)
    _function(
        core, "CFURLGetFileSystemRepresentation", c.c_bool,
        pointer, c.c_bool, pointer, c.c_long,
    )
    _function(objc, "objc_getClass", pointer, c.c_char_p)
    _function(objc, "sel_registerName", pointer, c.c_char_p)
    send = c.CFUNCTYPE(pointer, pointer, pointer)(("objc_msgSend", objc))
    drain = c.CFUNCTYPE(None, pointer, pointer)(("objc_msgSend", objc))
    trash = c.CFUNCTYPE(
        c.c_bool, pointer, pointer, pointer, c.POINTER(pointer), c.POINTER(pointer),
    )(("objc_msgSend", objc))
    return foundation, core, objc, send, drain, trash


def _url_path(core, url) -> Path:
    buffer = c.create_string_buffer(4096)
    if not url or not core.CFURLGetFileSystemRepresentation(url, True, buffer, len(buffer)):
        raise FileChangedError("macOS не вернула проверяемый путь")
    return Path(os.fsdecode(buffer.value))


def _verified_url_path(core, url, descriptor: int) -> Path:
    reported = _url_path(core, url)
    actual = directory_path(descriptor)
    if normalize("NFC", str(reported)) != normalize("NFC", str(actual)):
        raise FileChangedError("Путь macOS не совпадает с путём открытого файла")
    return actual


def move_reference_to_trash(path: Path, descriptor: int, check: Callable[[Path], None]) -> Path:
    _, core, objc, send, drain, trash = _trash_api()
    selector = objc.sel_registerName
    pool = send(objc.objc_getClass(b"NSAutoreleasePool"), selector(b"new"))
    path_url = reference = resolved = None
    try:
        raw = os.fsencode(inode_path(descriptor))
        path_url = core.CFURLCreateFromFileSystemRepresentation(None, raw, len(raw), False)
        if path_url:
            reference = core.CFURLCreateFileReferenceURL(None, path_url, None)
        if not reference:
            raise FileChangedError("Не удалось создать файловую ссылку macOS")
        resolved = core.CFURLCreateFilePathURL(None, reference, None)
        manager = send(objc.objc_getClass(b"NSFileManager"), selector(b"defaultManager"))
        destination = c.c_void_p()
        error = c.c_void_p()
        action = selector(b"trashItemAtURL:resultingItemURL:error:")
        resolved_path = _verified_url_path(core, resolved, descriptor)
        if resolved_path != path:
            raise FileChangedError("Файловая ссылка вне проверенного промежуточного каталога")
        check(resolved_path)
        if not trash(manager, action, reference, c.byref(destination), c.byref(error)):
            raise OSError("Системная корзина macOS отказала в переносе")
        return _verified_url_path(core, destination, descriptor)
    finally:
        for value in (resolved, reference, path_url):
            if value:
                core.CFRelease(value)
        if pool:
            drain(pool, selector(b"drain"))
