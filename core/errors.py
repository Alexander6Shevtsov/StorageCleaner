from threading import Event


class ScanCancelled(Exception):
    pass


class FileChangedError(OSError):
    pass


def check_cancel(cancel: Event) -> None:
    if cancel.is_set():
        raise ScanCancelled("Проверка отменена")
