import os
from ctypes import CDLL, CFUNCTYPE, c_char_p, c_void_p
from pathlib import Path


def set_dock_icon(icon_path: Path) -> None:
    try:
        objc = CDLL("/usr/lib/libobjc.A.dylib")
        get_class = objc.objc_getClass
        get_selector = objc.sel_registerName
        for lookup in (get_class, get_selector):
            lookup.argtypes = [c_char_p]
            lookup.restype = c_void_p

        send = CFUNCTYPE(c_void_p, c_void_p, c_void_p)(("objc_msgSend", objc))
        send_bytes = CFUNCTYPE(c_void_p, c_void_p, c_void_p, c_char_p)(
            ("objc_msgSend", objc)
        )
        send_object = CFUNCTYPE(c_void_p, c_void_p, c_void_p, c_void_p)(
            ("objc_msgSend", objc)
        )
        send_action = CFUNCTYPE(None, c_void_p, c_void_p, c_void_p)(
            ("objc_msgSend", objc)
        )
        release = CFUNCTYPE(None, c_void_p, c_void_p)(("objc_msgSend", objc))
    except (OSError, AttributeError):
        return

    application = send(get_class(b"NSApplication"), get_selector(b"sharedApplication"))
    filename = send_bytes(
        get_class(b"NSString"), get_selector(b"stringWithUTF8String:"), os.fsencode(icon_path)
    )
    image = send_object(
        send(get_class(b"NSImage"), get_selector(b"alloc")),
        get_selector(b"initWithContentsOfFile:"),
        filename,
    )
    if image:
        try:
            send_action(application, get_selector(b"setApplicationIconImage:"), image)
        finally:
            release(image, get_selector(b"release"))
