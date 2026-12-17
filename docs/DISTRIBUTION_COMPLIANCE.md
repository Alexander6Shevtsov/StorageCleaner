# Аудит распространения StorageCleaner 1.0.0

Дата проверки 11 декабря 2026 года. Ветка `feature/distribution-compliance`,
база `739f6f736aaee8bc457c3c58184a7de267d01294` и изменения аудита.
Проверяемый пакет собран локально на Apple Silicon с macOS 27.2.1 и
Xcode 27.2. Хеш конкретного DMG и состав приложения зафиксированы в
[SBOM CycloneDX 1.6](StorageCleaner-1.0.0-macos-arm64.cdx.json).
Журналы сборки, тестов, проверки происхождения и замены QtCore сохранены
локально в `dist/macos-distribution-audit/evidence`.

Дополнение в ветке `feature/lgpl-provenance` от 11 декабря 2026 года
подтверждает происхождение восьми нативных файлов Qt из Qt Online
Installer и идентифицирует связанные записи Coin. SHA-256 образа
относится к уже собранному артефакту PR №8. Текущая проверка уточнила
SBOM без пересборки образа. [Доказательства происхождения Qt](QT_PROVENANCE.md)

| Область | Статус | Заключение |
|---|---|---|
| Техническая готовность локального пакета | PASS | Сборка ARM64, подпись ad-hoc, ресурсы, DMG, тесты и локальный запуск с модифицированной QtCore проверены. Минимум macOS 26.0 установлен по Mach-O. Фактический запуск проверен на macOS 27.2.1. |
| Лицензионная готовность публичной поставки | BLOCKED | Нужны привязка поставки библиотек к полным соответствующим исходникам и подтверждение полного состава статических включений и атрибуций. |
| Штатная установка через Gatekeeper | FAIL | Локальный `spctl --assess --type execute` отклонил ad-hoc-пакет. Нужны Developer ID, Hardened Runtime, нотарификация и проверка итоговой загрузки. |

Результаты ниже относятся к историческому пакету CPython 3.14.10 / OpenSSL 3.5.9. Для текущего кандидата с Python 3.14.11 требуется новый SBOM и повторная проверка. См. [обновление runtime](PYTHON_RUNTIME_UPDATE.md). Исторические ресурсы и результаты доступны в коммите `968f2d7`.

## Матрица требований

PASS применён к конкретному проверенному утверждению. BLOCKED означает
недостаток материалов или подходящего артефакта для проверки.

| Требование и первичный источник | Фактическое состояние и выполненные действия | Проверяемое доказательство | Статус |
|---|---|---|---|
| MIT. Сохранить уведомление и текст в распространяемой копии. [MIT проекта](../LICENSE) | Лицензия собственного кода сохранена. Открывается из настроек и находится в пакете. | `git diff -- LICENSE`, `Contents/Resources/Licenses/LICENSE`, регрессия настроек. | PASS |
| LGPLv3 §4(a–b). Заметное уведомление и обе лицензии. [LGPLv3](https://www.gnu.org/licenses/lgpl-3.0.html) | В настройках явно указан LGPLv3. Пользователь может прочитать полные тексты LGPLv3 и GPLv3, уведомления и инструкции из пакета. | Тексты побайтово совпадают с [копиями FSF](https://ftp.gnu.org/gnu/Licenses/). Сборка проверяет обязательные ресурсы. | PASS |
| LGPLv3 §4(c). Добавить уведомление о библиотеке в показ авторских уведомлений во время выполнения, если приложение их показывает. [LGPLv3](https://www.gnu.org/licenses/lgpl-3.0.html) | Уведомления и атрибуции находятся в том же диалоге настроек, в котором доступен MIT. | `THIRD_PARTY_NOTICES.md` открывается первым. Регрессия и Cocoa-диагностика проверяют диалог и переключение текстов. | PASS |
| LGPLv3 §4. Сохранить возможность модификации библиотек и обратной разработки для отладки изменений. [LGPLv3](https://www.gnu.org/licenses/lgpl-3.0.html) | В документации и уведомлении эти права указаны явно. Дополнительной EULA в поставке нет. | [Уведомления](THIRD_PARTY_NOTICES.md) и [инструкции](LGPL_RELINKING.md), которые включены в пакет. | PASS |
| LGPLv3 §4(d)(1). Проверить работу с интерфейсно совместимой изменённой библиотекой в локальной ad-hoc-сборке. [LGPLv3](https://www.gnu.org/licenses/lgpl-3.0.html) | QtCore динамически загружена после изменения значения `qVersion()`, замены и повторной подписи временной копии. | Маркер `6.12.9`, Cocoa, `DYLD_PRINT_LIBRARIES`, `codesign --verify --deep --strict`. Подробности ниже. | PASS |
| LGPLv3 §4(d)(1). Подтвердить работу механизма замены в выбранной схеме публичной доставки. [LGPLv3](https://www.gnu.org/licenses/lgpl-3.0.html) | Для образа с Developer ID, Hardened Runtime и карантином загрузки испытание ещё предстоит. | Проверена локальная ad-hoc-сборка. Материалы для будущего испытания приведены ниже. | BLOCKED |
| LGPLv3 §4(d)(0). Предоставить материалы повторной сборки и связывания Combined Work, если выбран этот способ. [LGPLv3](https://www.gnu.org/licenses/lgpl-3.0.html) | Для локального пакета выбран механизм §4(d)(1). Материалы §4(d)(0) пригодятся, если итоговая схема подписи помешает замене. | Динамическая поставка и инструкция по замене. | NOT APPLICABLE для выбранного способа |
| LGPLv3 §4(e), GPLv3 §6. Installation Information при применимых условиях передачи User Product. [LGPLv3](https://www.gnu.org/licenses/lgpl-3.0.html) · [GPLv3](https://www.gnu.org/licenses/gpl-3.0.html) | В предполагаемой схеме скачивается отдельное приложение. Передачи прав на устройство, с которым поставляется программа, эта схема не предусматривает. Инструкции локальной установки изменённой копии приложены. | [Формат дистрибутива](MACOS_BUILD.md) и [инструкция установки](LGPL_RELINKING.md). | NOT APPLICABLE для описанной схемы |
| Происхождение QtBase и QtSvg в этом DMG | Найдены официальные SPDX, полные ревизии, профиль сборки Coin и идентичный перевод из Installer. | Совпали UUID и хеши трёх секций всех восьми ARM64 Mach-O, а также `ExternalDocumentRef` колеса для QtBase и QtSvg. [Проверка](QT_PROVENANCE.md) | PASS |
| Привязка PySide6 и Shiboken к исходному дереву сборки | Журнал Coin на коммите тега подтверждает команды и точный порядок всех записей в обоих колёсах. | [Coin и сравнение ZIP](QT_PROVENANCE.md#ревизии-coin-и-конфигурация). SHA-256 выходных файлов Coin и сведения о возможных правках пока отсутствуют. | BLOCKED |
| GPLv3 §1, применяемый к LGPL-библиотекам. Собрать полный Corresponding Source. [GPLv3](https://www.gnu.org/licenses/gpl-3.0.html) · [Пояснения Qt](https://www.qt.io/development/open-source-lgpl-obligations) | Архивы проверены по хешам. Совпадают ревизии Qt и исходники REUSE. Журналы Coin подтверждают конфигурацию Qt, входное колесо NumPy и команду сборки PySide/Shiboken. | [Манифест](../packaging/macos/lgpl-sources.json) и [проверка исходников](QT_PROVENANCE.md). Для закрытия нужны недостающие входы генерации и подтверждение происхождения выходных колёс. [Запрос](QT_PROVENANCE_REQUEST.md) | BLOCKED |
| GPLv3 §6(d). При публичном размещении DMG обеспечить равноценный бесплатный доступ к соответствующим исходникам. [GPLv3](https://www.gnu.org/licenses/gpl-3.0.html) | Способ поставки описан. Публичный DMG и полный архив исходников ещё не размещены. | [Инструкция для выпуска](LGPL_SOURCES.md). На момент первичного аудита список Releases был пуст. На 17.12.2026 опубликованы только исходники: [v.1.0.0](https://github.com/Alexander6Shevtsov/StorageCleaner/releases/tag/v.1.0.0) и [v1.1.0-rc.1](https://github.com/Alexander6Shevtsov/StorageCleaner/releases/tag/v1.1.0-rc.1), без загруженных бинарных файлов. Публичная поставка DMG не разрешена. | BLOCKED |
| GPLv3 §5–6. Лицензия на конкретные Qt-модули и отсутствие несовместимой поставки GPL-only кода. [GPLv3](https://www.gnu.org/licenses/gpl-3.0.html) · [Qt 6.12](https://doc.qt.io/qt-6.12/licensing.html) · [Qt for Python](https://doc.qt.io/qtforpython-6/licenses.html) | Для подтверждённых Qt frameworks, плагинов и bindings SPDX предусматривают LGPLv3. Для `qtbase_ru` применимость LGPL подтверждена правилом исходного архива. | SPDX QtBase/QtSvg, SPDX из обоих колёс, `licenseRule.json` и побайтовое совпадение `qtbase_ru.qm`. Остаётся проверить полный перечень условно включённого кода. | BLOCKED |
| PSF License Version 2 §§2–3. Сохранить условия и уведомление PSF, описать изменения в производной версии CPython, если они внесены. [CPython 3.14.10](https://github.com/python/cpython/blob/v3.14.10/LICENSE) | Упаковка переносит runtime CPython 3.14.10 из установки python.org, выбирает ARM64 и адаптирует пути загрузки/подпись. Патчей исходного кода CPython нет. Поставляются текст лицензии и приложение с атрибуциями. | `CPython-3.14.10.txt` совпадает с `LICENSE` архива CPython. Сценарий сборки и SBOM фиксируют путь и набор компонентов. | PASS |
| Apache-2.0 §4 и разрешительные лицензии подтверждённых компонентов. Сохранить тексты и применимые уведомления OpenSSL, Zstandard, liblzma, HACL* и libmpdec. [OpenSSL 3.5.9](https://github.com/openssl/openssl/blob/openssl-3.5.9/LICENSE.txt) · [CPython, код HACL* и libmpdec](https://github.com/python/cpython/tree/v3.14.10/Modules) · [Zstandard](https://github.com/facebook/zstd/blob/v1.5.7/LICENSE) | Тексты поставляются для всех перечисленных компонентов. В официальном архиве OpenSSL 3.5.9 отдельного `NOTICE` нет. Уведомление FreeType также добавлено. | Версии OpenSSL/Zstandard наблюдаемы в Mach-O. `nm` подтверждает liblzma, HACL* и libmpdec. Тексты HACL* и libmpdec извлечены из CPython 3.14.10. | PASS |
| BSD-3-Clause для кода из заголовков C API NumPy 2.4.6 в Shiboken. [Лицензия NumPy](https://github.com/numpy/numpy/blob/v2.4.6/LICENSE.txt) | В DMG PR №8 нет текста BSD-3-Clause NumPy. Проверочный DMG содержит полный текст и атрибуцию. Верификатор проверяет SHA-256 текста. | Заголовок из колеса, диагностика в Shiboken, трассировка зависимостей заголовка и побайтовое совпадение лицензии с upstream. [Проверка](QT_PROVENANCE.md#сторонний-код-и-атрибуции) | FAIL для DMG PR №8, PASS для этого требования в проверочном DMG |
| MPL-2.0 §3.1–3.4. Сохранить уведомление и предоставить исходную форму Public Suffix List. [MPL 2.0](https://www.mozilla.org/en-US/MPL/2.0/) | В пакет добавлена явная атрибуция и инструкция получения точной ревизии. Исходная форма скачивается и проверяется по SHA-256. | `psl-make-dafsa` регенерирует `psl_data.cpp` побайтово. Массив DAFSA содержит 56 135 байт и целиком присутствует в QtNetwork по смещению `0x11de3d`. | PASS |
| Лицензии всех встроенных компонентов Qt. Сохранить применимые уведомления и условия. [Qt Third-Party Licenses](https://doc.qt.io/qt-6/licenses-used-in-qt.html) · [Qt SBOM](https://doc.qt.io/qt-6.12/sbom.html) | Документы точной сборки подтверждают вендорные FreeType 2.15.0, HarfBuzz 15.1.0, libpng 1.6.59 и PCRE2 10.49. Учтены атрибуции исходного кода Core, Gui, DBus, Network и Cocoa из SPDX. | Граф зависимостей SPDX, заголовки конфигурации и бинарные наблюдения. Для состава после линковки и условных атрибуций нужна дополнительная сверка. [Таблица компонентов](QT_PROVENANCE.md#сторонний-код-и-атрибуции) | BLOCKED для полноты |
| PyInstaller. Условия Bootloader Exception и Apache-2.0 для runtime hooks. [PyInstaller License](https://pyinstaller.org/en/stable/license.html) · [COPYING.txt 6.22.3](https://github.com/pyinstaller/pyinstaller/blob/v6.22.3/COPYING.txt) | Стандартный bootloader применяется с исключением. Runtime hooks и утилиты учитываются отдельно по Apache-2.0. Текст условий включён. | `PyInstaller-6.22.3.txt`, CArchive и PYZ в SBOM. GPL-инструменты упаковки в дистрибутив не входят. | PASS |
| Штатная доставка Apple. Developer ID, Hardened Runtime, secure timestamp и нотарификация. [Apple](https://developer.apple.com/documentation/security/notarizing-macos-software-before-distribution) | В итоговом локальном артефакте действует ad-hoc-подпись без Team ID. Gatekeeper отклонил приложение. | `codesign -dv --verbose=4`, `spctl --assess --type execute --verbose=4`. | FAIL |

## Проверочный пакет с уведомлением NumPy

Локальный пакет из тех же готовых колёс собран в
`dist/macos-provenance-notices`. SHA-256 его DMG
`f51095a4ba220439f7eaa9c925fe5c1a39273c6d8179b48113b118c53da7aa9c`.
В смонтированном только для чтения образе побайтово проверены лицензия
NumPy, обновлённые уведомления и манифест исходников. Прошли
`codesign --verify --deep --strict`, `verify_bundle.py`,
`hdiutil verify` и проверка SHA-256 DMG. Все 17 Mach-O Qt for Python
дали те же ARM64 UUID и SHA-256 сравниваемых секций, что в PR №8.
Текст NumPy в этом проверочном пакете подтверждён. Публичная
готовность остаётся заблокирована полнотой исходников, атрибуций
и проверкой схемы подписи и замены библиотек.

После изменений повторно прошли все 235 тестов на CPython 3.13.15
и отдельно все 235 на 3.14.10. В репозитории SBOM версии 3 описывает
прежний DMG PR №8 и сохраняет его SHA-256.

## Повторное ревью ветки

Генератор SBOM ранее присваивал доказательства происхождения по одному
хешу DMG. Теперь он подтверждает также инвентарь файлов и символьных
ссылок соответствующего приложения. Он учитывает NumPy 2.4.6 при
совпадении SHA-256 Shiboken с проверенным бинарником. SBOM прежнего
и исправленного пакетов проверены по официальной JSON Schema
CycloneDX 1.6. Сочетание старого DMG и нового приложения отклонено.

Проверка ресурсов теперь сверяет байты текста NumPy по SHA-256
с upstream. Временная копия приложения с пустым файлом была отклонена,
как и копия без файла. Подлинный ресурс и атрибуция проверены в
исправленном пакете.

## Инвентарь бинарного пакета

- 161 файл и символическая ссылка, включая 62 физических Mach-O.
  Один исполняемый файл PyInstaller. 17 Mach-O Qt
  for Python, включая шесть frameworks Qt, шесть bindings, два плагина
  и три Mach-O PySide6/Shiboken. Остальные 44 относятся к CPython и его
  зависимостям. SBOM содержит SHA-256 файлов, внутренние symlinks,
  `LC_UUID`, install names, зависимости, rpath и deployment targets.
- CArchive содержит 9 записей, включая точку входа, bootstraps и PYZ.
  В PYZ 170 модулей, в `base_library.zip` 155 записей. Все имена есть в
  SBOM. В пакете есть `libqcocoa.dylib`, `libqmacstyle.dylib` и
  `qtbase_ru.qm`. Qt QML/Quick, TLS-плагины Qt, Tk/Tcl, runtime NumPy,
  PyInstaller CLI и средства сборки отсутствуют в физических файлах
  и Python-архивах. macOS поставляет системные библиотеки, включая
  zlib, bzip2 и libffi.
- В Wheel SPDX встречаются исходные модули Qt for Python, QML,
  генераторы, CPython 3.13.7 и NumPy 2.4.6 как зависимость заголовков
  сборки. Позднейшая проверка обнаружила код из этих заголовков в Shiboken.
  Эти SPDX поставляются как справочные документы поставщика. Из двух
  колёс PyPI, сверенных с lock-файлом по SHA-256, для всех 17 собранных
  Mach-O совпали ARM64 `LC_UUID` и SHA-256 секций
  `__TEXT,__text`, `__TEXT,__cstring` и `__TEXT,__const`, где секции
  присутствуют. Совпали тексты включённых SPDX и `qtbase_ru.qm`.
  QtBase-атрибуции охватывают дополнительные конфигурации и платформы.
  Версия runtime CPython в пакете 3.14.10. Все 44 Mach-O CPython
  и его зависимостей совпали по тем же секциям и UUID с локальной
  поставкой python.org. Receipt `org.python.Python.PythonFramework-3.14`
  присутствует на сборочной машине.
- Выборочные доказательства статических включений. В QtCore найдена строка
  `10.49 2026-09-28` PCRE2. В QtGui определён `FT_Init_FreeType`;
  обнаружены строки HarfBuzz 15.1.0, libpng 1.6.59 и диагностическое
  сообщение MD4C. В QtNetwork определён `qIsEffectiveTLD` и найден
  массив DAFSA с SHA-256
  `29ca3097cce88c5607ac287fa07b9f783a8c782ba5dc3e8c51481f3881554e8c`.
  Атрибуции libpsl включают изменения Qt, представленные в архиве QtBase.
  В CPython подтверждены символы `lzma_version_string`, `mpd_*` и
  `_Py_LibHacl_Hacl_Hash_*` в соответствующих расширениях. Дополнительные
  атрибуции CPython описывают встроенные Mersenne Twister, SipHash,
  strtod/dtoa и Python Zstandard bindings. Отдельная проверка каждого
  вендорного объекта Qt и CPython требует build manifest/link map.
- Архивы QtBase, QtSvg, QtTranslations и QtTools содержат `.tag`
  `5af1a37e31a869cd6eb8a73d82e2c71a450e6634`,
  `ce2d9787bf7c6e4d9ab79b33b99ebbcfec7aef00`,
  `201bdab42f65751f1392b38a5f64ecccc9a0657d` и
  `2bcebd46216b38bf66775a5d42b7f72c6501e686` соответственно.
  Тег PySide `v6.12.1` указывает на
  `64a6b68ee0c82fe10e73235113f6362593c33a9a`. Архив PySide
  содержит `setup.py`, `coin_build_instructions.py` и
  `create_wheels.py`. SPDX указывает CMake 4.3.2, Ninja 1.10.2,
  AppleClang 17.0.0.17000319, linker 1221.4 и CPython 3.13.7
  для сборки bindings. Эти метаданные сами по себе не связывают
  ревизии исходников и эффективную конфигурацию с колёсами.

## Практическая замена LGPL-библиотеки

Временная копия итогового пакета сохранила
`QtCore.framework/Versions/Current → A` и ссылки на
`Versions/A/QtCore`. У ARM64 QtCore идентификатор `@rpath/QtCore`.
`QtCore.abi3.so` ссылается на него и имеет
`LC_RPATH @loader_path/..`. Плагин Cocoa имеет
`LC_RPATH @loader_path/../../../..`. В копии заменён реальный
Mach-O QtCore. Возвращаемая `qVersion()` строка была изменена
с `6.12.1` на `6.12.9` в той же позиции `0x4dadf6`. Динамические
имена, архитектура и экспорты сохранены. SHA-256 оригинальной QtCore
`ee6c492b184720caa783a2fae3a7330b6f0aa7080a3d012ee8104ba9be8e7180`.
После замены и подписи получен
`be786f934376f57c51e0bac26d71cc724dd90fc279eb2d8a8aabb6c7733ff511`.

Framework подписан ad-hoc первым, приложение вторым. Проверка
`codesign --verify --deep --strict` прошла. Исходный frozen entry
point из изменённой копии запустился и продолжал работать через 3
секунды. Dyld зарегистрировал загрузку QtCore и плагина Cocoa из
этой копии. SIP и оценки Gatekeeper оставались включены.

В отдельной диагностической сборке с теми же QtCore и Qt-плагинами
автоматизированный сценарий Cocoa вызвал обычную точку входа программы.
С маркерами `6.12.1` до замены и `6.12.9` после замены сценарий
прочитал тексты лицензий, просканировал четыре тестовых файла, нашёл
одну группу файловых дубликатов, одно совпадение содержимого разных
ZIP и экспортировал JSON и Markdown. Выбор путей автоматизирован
через тестовые ответы на диалоги. Временная модификация внесена в
Mach-O. Сборка изменённого QtCore из C++ и замена PySide6/Shiboken
по отдельности в эту проверку не входят.

## Тесты Python в PR №8

`QT_QPA_PLATFORM=offscreen python -B -W error -m unittest discover -v`
успешно запущен под CPython 3.13.15 и 3.14.10. По 235 тестов на каждой версии,
включая 232 прежних и три регрессии загрузки локальных и bundled-документов
и диалога лицензий. Отдельно проверены скачивание и режим `--verify-only`
для шести входов манифеста и отказ при неверном SHA-256.

## Сборка, подпись и SHA-256

Итоговый пакет находится в `dist/macos-distribution-audit`. Пройдены
`codesign --verify --deep --strict`, `verify_bundle.py`, проверка DMG
через `hdiutil verify`, `shasum -a 256 -c` и сравнение SBOM
смонтированного только для чтения образа с локальной копией приложения.
В DMG проверена ссылка `Applications → /Applications`. SHA-256
`StorageCleaner-1.0.0-arm64.dmg`
`49fb5d492a8aaaf399b7b3aefda7a015600a6b6ba7c05fec211b15fb564ba065`.

## Публикация через GitHub

В двух workflow ветки отсутствуют действия публикации релизов и
загрузки артефактов. В `macos-build.yml` разрешение `contents: read`,
образ проверяется в runner. Публичный GitHub API вернул HTTP 200,
ноль Releases и ноль текущих артефактов Actions. Публикация в ходе
аудита не выполнялась. [Workflow macOS](../.github/workflows/macos-build.yml) ·
[GitHub Releases](https://api.github.com/repos/Alexander6Shevtsov/StorageCleaner/releases) ·
[GitHub Actions Artifacts](https://api.github.com/repos/Alexander6Shevtsov/StorageCleaner/actions/artifacts)

## Проверка diff в PR №8

`git diff --check` прошёл. Изменения версии, сканирования, форматов
отчётов и MIT отсутствуют.

## Будущая подпись и нотарификация

1. Завершить лицензирование и подготовить соответствующие исходники.
   Зафиксировать упаковку, хеши входов, конфигурацию и итоговый SBOM.
2. Когда доступен сертификат Developer ID Application, подписать
   вложенный нативный код изнутри наружу, затем основное приложение.
   Для основного исполняемого файла включить Hardened Runtime
   (`--options runtime`) и использовать secure timestamp
   (`--timestamp`). Проверить Team ID и минимальные entitlements.
   Вложенные frameworks, dylib, bindings и плагины должны иметь
   действующие подписи. Использовать `--deep` при проверке целостности.
   [Требования Apple](https://developer.apple.com/documentation/security/notarizing-macos-software-before-distribution)
3. Начать с включённой Library Validation. Проверить локальный сценарий
   на копии реально подписанного пакета. При замене подпись исходного
   пакета и привязка к нотариальному билету теряются. Пользовательскую
   переподпись следует подтвердить на чистом Mac с включёнными SIP,
   Gatekeeper и обычным карантином загрузки. Если потребуется
   `com.apple.security.cs.disable-library-validation`, отдельно
   проверить необходимость этого исключения. Оно расширяет круг
   загружаемого кода и само по себе не восстанавливает подпись
   изменённого пакета. Если схема §4(d)(1) для итогового образа
   не работает, подготовить и проверить полный вариант §4(d)(0)
   и инструкции установки или изменить схему упаковки.
   [Library Validation](https://developer.apple.com/documentation/bundleresources/entitlements/com.apple.security.cs.disable-library-validation) ·
   [LGPLv3 §4](https://www.gnu.org/licenses/lgpl-3.0.html)
4. Собрать и подписать итоговый DMG, отправить его через
   `xcrun notarytool submit … --wait`, проверить отчёт, прикрепить
   и проверить билет командами `xcrun stapler staple` и
   `xcrun stapler validate`. Повторно вычислить SHA-256 DMG и SBOM.
   Проверить подпись, политики установщика и обычный запуск после
   загрузки DMG на чистую поддерживаемую macOS ARM64. Желательна
   проверка запуска с прикреплённым билетом без сети.
   [Нотарификация Apple](https://developer.apple.com/documentation/security/notarizing-macos-software-before-distribution)

## Препятствия для публичного распространения

1. Подтвердить у Qt Group привязку колёс к задаче Coin, получить
   сборочные входы и проверить полный набор статических включений и
   атрибуций. При недоступности материалов собрать LGPL-библиотеки
   из зафиксированных исходников. [Запрос](QT_PROVENANCE_REQUEST.md) ·
   [Оценка собственной сборки](QT_SOURCE_BUILD.md)
2. Подготовить проверенный архив Corresponding Source и разместить
   его рядом с DMG с эквивалентным доступом для получателя.
3. Подписать и нотарифицировать финальный образ, подтвердить
   штатный запуск через Gatekeeper и право практической замены
   LGPL-библиотек в выбранном варианте доставки.
