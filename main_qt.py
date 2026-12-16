import sys


def main() -> int:
    if sys.argv[1:] == ["--runtime-info"]:
        from qt_ui.runtime_info import print_runtime_info
        return print_runtime_info()
    try:
        from qt_ui.application import run_application
    except ModuleNotFoundError as failure:
        if failure.name in ("PySide6", "shiboken6"):
            print(
                "Для Qt-интерфейса требуется PySide6 Essentials. "
                "Выберите окружение с зависимостями из requirements-qt.txt. "
                "Резервный интерфейс запускается через main.py.",
                file=sys.stderr,
            )
            return 1
        raise
    return run_application()


if __name__ == "__main__":
    raise SystemExit(main())
