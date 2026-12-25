# Сторонние компоненты StorageCleaner для macOS

StorageCleaner © 2026 Александр Шевцов. Собственный код и фирменные иконки
распространяются по MIT. Приложение использует Qt, PySide6 и Shiboken на
условиях LGPLv3. Пользователь вправе модифицировать эти библиотеки для
собственного применения и выполнять обратную разработку для отладки
таких модификаций. [LGPLv3 §4](https://www.gnu.org/licenses/lgpl-3.0.html)

Откройте **Настройки → Лицензии** для чтения и копирования уведомлений и
текстов лицензий. Файлы также находятся в `Contents/Resources/Licenses`.
Инструкции включены в поставку. [Исходники](LGPL_SOURCES.md) ·
[Замена библиотек](LGPL_RELINKING.md)

| Компонент | Версия | Лицензия и уведомление |
|---|---|---|
| Qt Core, DBus, GUI, Network, SVG, Widgets, плагины Cocoa и macOS Style, перевод `qtbase_ru` | 6.12.1 | Qt © The Qt Company и участники Qt Project, перевод © участники сообщества Qt. Выбран вариант LGPLv3. Прилагаются тексты LGPLv3 и GPLv3. `QtBase-6.12.1-third-party.txt` содержит атрибуции стороннего кода, включая атрибуции для альтернативных конфигураций Qt и XSVG. |
| PySide6 Essentials и Shiboken | 6.12.1 | Qt for Python © The Qt Company и участники Qt Project. Выбран вариант LGPLv3. Сторонние атрибуции Qt for Python и список файлов поставщика находятся в прилагаемых SPDX. |
| Qt-owned Darwin permission handlers (Bluetooth, Calendar, Camera, Contacts, Microphone), статически включённые в `QtCore.abi3.so` | 6.12.1 | Qt © The Qt Company и участники Qt Project, LGPLv3. Это часть Qt/PySide, не пять сторонних библиотек. Наличие кода не означает запрос разрешений ОС. |
| Double Conversion | 3.4.0 | BSD-3-Clause, The V8 project authors. Входы статической линковки QtCore подтверждены, точный состав сохранённых объектов не установлен; текст в `QtBase-6.12.1-third-party.txt`. |
| Заголовки libdbus-1 | 1.13.12 | AFL-2.1 OR GPL-2.0-or-later, CodeFactory AB, Red Hat, Inc. Header-derived code; отдельная libdbus не поставляется, есть механизм динамической загрузки при наличии. См. `QtBase-6.12.1-third-party.txt`. |
| Код из заголовков C API NumPy в Shiboken | 2.4.6 | BSD-3-Clause. Copyright © 2005–2025 NumPy Developers. См. `NumPy-2.4.6.txt`. |
| Public Suffix List в QtNetwork | `e452c7058d6946bd76952b128c12f5ce87a5acb8` | MPL-2.0. Исходный список создан Jo Hermans и поддерживается сообществом Public Suffix List. Текст MPL-2.0 включён в `QtBase-6.12.1-third-party.txt`. Сценарий из `LGPL_SOURCES.md` получает исходник этой ревизии под MPL-2.0. |
| CPython, стандартная библиотека и бинарные расширения | 3.14.11 | Python Software Foundation License и лицензии включённых компонентов. См. `CPython-3.14.11.txt` и `CPython-third-party.rst`. |
| SQLite, статический код в `_sqlite3` | 3.50.4 | Public domain, [правовой статус SQLite](https://sqlite.org/copyright.html). Версия и source ID подтверждены в контрольном бинарнике. |
| Expat, статический код в `pyexpat` | 2.11.0 | MIT, Thai Open Source Software Center Ltd, Clark Cooper и Expat maintainers. Полный текст `Expat-2.11.0.txt` в предлагаемом наборе ресурсов; в контрольном образе имеется более ранняя сводная атрибуция CPython. |
| OpenSSL | 3.5.10 | Apache-2.0. OpenSSL Project Authors. См. `OpenSSL-3.5.10.txt`. |
| XZ Utils / liblzma | 5.2.3 | Код liblzma в расширении `_lzma` выпущен в public domain. См. `XZ-5.2.3.txt`. |
| Zstandard | 1.6.0 | BSD-3-Clause. Meta Platforms, Inc. и аффилированные лица. См. `Zstandard-1.6.0.txt`. |
| HACL* в расширениях CPython для хеширования | `8ba599b2f6c9701b3dc961db895b0856a2210f76` | MIT. INRIA, CMU, Microsoft Corporation и HACL* Contributors. См. `HACL-star-8ba599b.txt`. |
| libmpdec в `_decimal` CPython | 4.0.1 | BSD-2-Clause. Stefan Krah. См. `libmpdec-4.0.1.txt`. |
| PyInstaller | 6.22.3 | Bootloader и loader под GPL-2.0-or-later с Bootloader Exception. Встроенные runtime hooks и вспомогательные модули под Apache-2.0. См. `PyInstaller-6.22.3.txt`. |

Portions of this software are copyright © 2026 The FreeType Project
(www.freetype.org). All rights reserved.

CPython используется в сборке python.org для macOS. Нативные зависимости
из `/System/Library` и `/usr/lib`, в том числе zlib, bzip2 и libffi,
предоставляет macOS. Инструменты анализа и упаковки указаны в
`packaging/macos/requirements.txt`. NumPy используется при сборке Shiboken
и не требуется для запуска StorageCleaner. SPDX-файлы Qt for Python описывают
поставку колёс, включая модули и инструменты, за пределами данного пакета.
Версии CPython, OpenSSL и Zstandard в таблице относятся к текущей конфигурации сборки. Повторная проверка фактического состава нового DMG обязательна. [Обновление runtime](https://github.com/Alexander6Shevtsov/StorageCleaner/blob/64ed0766512afc26d243a2084d9c4e45c8b13559/docs/PYTHON_RUNTIME_UPDATE.md).
Состав подтверждён для локального образа 1.1.0 ревизии `40478fa` в аудите
25.12.2026. Список не объявляется исчерпывающим. Полные соответствующие
исходники и тест замены для публичной подписанной сборки ещё не подтверждены.
Обновлённые уведомления и ресурс Expat предназначены для будущего пакета;
неизменённый контрольный DMG их не включает. Для будущей сборки Expat notice обязателен и проверяется по SHA-256. Исторический аудит PR №8 и
дополнительные документы доступны в [репозитории](https://github.com/Alexander6Shevtsov/StorageCleaner/tree/64ed0766512afc26d243a2084d9c4e45c8b13559/docs).

[Qt Licensing](https://doc.qt.io/qt-6.12/licensing.html) ·
[Third-Party Code Used in Qt](https://doc.qt.io/qt-6/licenses-used-in-qt.html) ·
[Qt for Python Licenses](https://doc.qt.io/qtforpython-6/licenses.html) ·
[PyInstaller License](https://pyinstaller.org/en/stable/license.html) ·
[CPython macOS BuildScript](https://github.com/python/cpython/tree/v3.14.11/Mac/BuildScript)
