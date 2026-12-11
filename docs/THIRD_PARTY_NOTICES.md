# Сторонние компоненты StorageCleaner для macOS

StorageCleaner © 2026 Александр Шевцов. Исходный код и фирменные иконки
распространяются по MIT. В приложении текст MIT, уведомления, тексты
сторонних лицензий и SPDX-файлы находятся в `Contents/Resources/Licenses`.

## Компоненты в пакете 1.0.0 ARM64

| Компонент | Версия | Лицензия и уведомление |
|---|---|---|
| Qt Core, DBus, GUI, Network, SVG, Widgets, плагины Cocoa и macOS Style, каталоги перевода | 6.12.1 | Qt © The Qt Company и участники Qt Project. Сборка использует вариант LGPLv3. Тексты LGPLv3 и GPLv3 включены. Атрибуции QtBase приведены в `QtBase-6.12.1-third-party.txt`, включая компоненты, применимость которых зависит от конфигурации Qt. |
| PySide6 Essentials и shiboken6 | 6.12.1 | Qt for Python © The Qt Company и участники Qt Project. Для включённых библиотек и bindings выбран вариант LGPLv3. Уведомления и перечни файлов исходных колёс приведены в SPDX поставщика. |
| CPython, стандартная библиотека и бинарные расширения | 3.14.10 | Python Software Foundation License и лицензии включённых компонентов. См. `CPython-3.14.10.txt` и `CPython-third-party.rst`. |
| OpenSSL (`libssl.3.dylib`, `libcrypto.3.dylib`) | 3.5.9 | Apache-2.0. См. `OpenSSL-3.5.9.txt`. |
| XZ Utils / liblzma (код в расширении `_lzma` CPython) | 5.2.3 | Уведомление XZ о public domain для liblzma и лицензиях остальных файлов исходной поставки. См. `XZ-5.2.3.txt`. |
| Zstandard (`libzstd.1.dylib`) | 1.5.7 | BSD-3-Clause. См. `Zstandard-1.5.7.txt`. |
| Bootloader, bootstrap и runtime hooks PyInstaller | 6.22.3 | GPL-2.0-or-later со специальным исключением для распространения собранного приложения. См. `PyInstaller-6.22.3.txt`. |

QtDBus и QtNetwork включены после анализа зависимостей Qt. Сетевые TLS-плагины
Qt, тестовые инструменты, QML, Tk/Tcl и пакеты инструментов сборки из
lock-файла отсутствуют в пакете. Динамические библиотеки Apple из
`/System/Library` и `/usr/lib` предоставляет macOS.

[Qt Licensing](https://doc.qt.io/qt-6.12/licensing.html) ·
[Third-Party Code Used in Qt](https://doc.qt.io/qt-6.12/licenses-used-in-qt.html) ·
[Qt for Python Licenses](https://doc.qt.io/qtforpython-6/licenses.html) ·
[PyInstaller License](https://pyinstaller.org/en/stable/license.html)

## Соответствующие исходники

- Qt 6.12.1, включая QtBase, QtSVG и QtTranslations. [Архивы Qt](https://download.qt.io/official_releases/qt/6.12/6.12.1/submodules/)
- PySide6 и Shiboken 6.12.1. [Архив Qt for Python](https://download.qt.io/official_releases/QtForPython/pyside6/PySide6-6.12.1-src/) · [Сборка Qt for Python](https://doc.qt.io/qtforpython-6/building_from_source/index.html)
- CPython 3.14.10 и сведения о поставке macOS. [Выпуск CPython](https://www.python.org/downloads/release/python-31410/) · [Скрипт сборки установщика](https://github.com/python/cpython/tree/v3.14.10/Mac/BuildScript)
- OpenSSL 3.5.9, liblzma 5.2.3, Zstandard 1.5.7 и PyInstaller 6.22.3. [OpenSSL](https://github.com/openssl/openssl/tree/openssl-3.5.9) · [XZ](https://github.com/tukaani-project/xz/tree/v5.2.3) · [Zstandard](https://github.com/facebook/zstd/tree/v1.5.7) · [PyInstaller](https://github.com/pyinstaller/pyinstaller/tree/v6.22.3)

Упаковка использует бинарники официальных колёс Qt for Python. PyInstaller
оставляет ARM64-срезы, корректирует пути динамической загрузки, размещает
файлы в пакете и подписывает их ad-hoc. Исходные тексты Qt и PySide6
проект не патчит. Хеши колёс и процедура упаковки приведены в
`packaging/macos/requirements.txt` и `docs/MACOS_BUILD.md`.

## Условия LGPLv3 для публичной поставки

1. Зафиксировать точный состав последнего образа, конфигурацию сборки
   Qt из колёс и применимые уведомления встроенных библиотек. Поставлять
   тексты лицензий и заметное уведомление об использовании LGPL-компонентов.
2. Обеспечить получателям доступ к полным соответствующим исходникам
   распространяемых LGPL-компонентов, включая изменения и скрипты сборки.
   Разместить их рядом с бинарным дистрибутивом либо реализовать другой
   способ, предусмотренный GPLv3 §6. Ссылки выше идентифицируют upstream.
   Публичную поставку соответствующего исходного кода ещё предстоит
   подготовить и проверить.
3. Предоставить и проверить способ использования ABI-совместимой
   модифицированной версии библиотеки. В тестовой копии приложения
   заменить нужный ARM64 framework, dylib или binding в
   `Contents/Frameworks`, сохранив структуру framework, ссылки
   и совместимые Mach-O install names. Затем локально подписать
   изменённые вложенные компоненты, после них пакет приложения, и
   проверить запуск. Для публичной схемы подписи подтвердить такой
   сценарий либо предоставить материалы и инструкции для повторной
   сборки и связывания согласно LGPLv3 §4. Включить Installation
   Information в случаях, где она требуется.
4. Условия распространения должны разрешать модификацию библиотек
   и обратную разработку для отладки этих изменений.

Доступность исходников, точный состав статически включённого кода Qt,
замена библиотек в распространяемой сборке и сценарий подписи Developer ID
с нотарификацией Apple остаются условиями готовности публичного релиза.
Текущий образ предназначен для локальной приёмки.

[GNU LGPLv3 и требования Qt](https://doc.qt.io/qt-6/lgpl.html) ·
[Нотарификация Apple](https://developer.apple.com/documentation/security/notarizing-macos-software-before-distribution)
