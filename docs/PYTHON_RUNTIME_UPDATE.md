# Обновление CPython до 3.14.11

Дата: 16 декабря 2026 года. База: `968f2d7167012be20d43de09f93aa9de50f82fff`. Задача [#18](https://github.com/Alexander6Shevtsov/StorageCleaner/issues/18).

## Объём

- CPython 3.14.10 → 3.14.11 (официальная серия 3.14).
- OpenSSL 3.5.9 → 3.5.10 как компонент официального macOS runtime. Не отдельное произвольное обновление пакета.
- Qt/PySide6 Essentials/Shiboken6 6.12.1, PyInstaller 6.22.3, хеши колёс и LGPL-архивы неизменны.

## Проверенные upstream-данные

- [Релиз CPython 3.14.11](https://www.python.org/downloads/release/python-31411/) от 8 декабря 2026 года.
- [macOS BuildScript 3.14.11](https://github.com/python/cpython/blob/v3.14.11/Mac/BuildScript/build-installer.py): OpenSSL 3.5.10 (SHA-256 исходного архива `809c73022dfbda5dc7c6c6908cb838d59cbbace61c02f4e6b5cbf0b3c456ca03`), liblzma 5.2.3, libmpdec 4.0.1. Tcl/Tk обновлён upstream с 9.0.4 до 9.0.5; Tcl/Tk исключён из автономного Qt-пакета.
- [CPython LICENSE](https://github.com/python/cpython/blob/v3.14.11/LICENSE) и [Doc/license.rst](https://github.com/python/cpython/blob/v3.14.11/Doc/license.rst): Git blob SHA совпадают с тегом 3.14.10. Существующий файл CPython-third-party.rst подтверждён как фрагмент upstream Doc/license.rst. Текст LICENSE перенесён без изменений под новым именем.
- [OpenSSL LICENSE.txt](https://github.com/openssl/openssl/blob/openssl-3.5.10/LICENSE.txt): Git blob SHA совпадает с существующим ресурсом OpenSSL 3.5.9. Текст перенесён без изменений под новым именем.
- [HACL* refresh.sh](https://github.com/python/cpython/blob/v3.14.11/Modules/_hacl/refresh.sh): ревизия `8ba599b2f6c9701b3dc961db895b0856a2210f76` не изменилась.

## Проверки и ограничения

| Проверка | Статус на момент подготовки изменений |
|---|---|
| Официальный исходный релиз, BuildScript и тексты лицензий | PASS |
| Pin Python и preflight сборки CPython/OpenSSL | Обновлены |
| Состав и хеши нового автономного приложения | NOT TESTED |
| GitHub Actions CI / macOS ARM64 build | Ожидается проверка PR |
| Нативные Cocoa E2E, запуск на macOS 26.0 | NOT TESTED |
| SBOM конечного пакета, полный состав и атрибуции встроенных зависимостей | NOT TESTED |
| Qt CVE и соответствующие исходники, подпись и нотарификация | BLOCKED для публичной поставки |

Новый SBOM генерируется после сборки и окончательной подписи. Генератор сохраняет исторические версии для точно идентифицированного ранее аудированного образа, а для нового кандидата требует актуальные лицензионные ресурсы. Наличие ресурсов и проверка версии интерпретатора при сборке не заменяют анализ фактических Mach-O и нативную приёмку. Старые отчёты и результаты тестов не переписываются. Публичные бинарные файлы не выпускаются.
