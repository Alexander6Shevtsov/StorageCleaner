# Происхождение Qt 6.12.1 в StorageCleaner 1.0.0

Проверка 11 декабря 2026 года в ветке `feature/lgpl-provenance`.
Проверяемый macOS ARM64 DMG имеет SHA-256
`49fb5d492a8aaaf399b7b3aefda7a015600a6b6ba7c05fec211b15fb564ba065`.
Документы ниже относятся к этому образу и указанным колёсам. [SBOM](StorageCleaner-1.0.0-macos-arm64.cdx.json)

## Артефакты и официальные SBOM

| Колесо из lock-файла | SHA-256 |
|---|---|
| `pyside6_essentials-6.12.1-cp310-abi3-macosx_14_0_universal2.whl` | `57145211a3d42fef0e03053e2e95558e9f46e719a7144533b04d50820666c66c` |
| `shiboken6-6.12.1-cp310-abi3-macosx_14_0_universal2.whl` | `65674daaf4722d392c7d01859bf26a38e878a7a7d9d49ae2a8eba49ff70df084` |

SHA-256 локальных колёс совпали с PyPI и lock-файлом. PyPI показывает загрузку
обоих файлов 1 декабря 2026 года через Twine 6.1.0 без Trusted Publishing.
Оба адреса PyPI Integrity API вернули HTTP 404. Из колёс выбраны ARM64-срезы.
Аудит PR №8 сопоставил их с 17 Mach-O приложения по `LC_UUID` и SHA-256
секций `__TEXT,__text`, `__TEXT,__cstring` и `__TEXT,__const`.
Новая проверка подтвердила также SHA-1 всех девяти целых Mach-O bindings и
runtime в колёсах по их записям `FileChecksum` в двух SPDX Qt for Python.
[Essentials на PyPI](https://pypi.org/project/PySide6-Essentials/6.12.1/) ·
[Shiboken на PyPI](https://pypi.org/project/shiboken6/6.12.1/)

Официальные SPDX находятся в `sbom/` внутри пакетов
`6.12.1-0-202611180803<module>-MacOS-MacOS_26-Clang-MacOS-MacOS_26-X86_64-ARM64.7z`
канала `qt.qt6.6121.clang_64`. Проверены опубликованные SHA-1 пакетов.
В QtBase, QtSvg и QtTools SHA-1 файлов `<module>-6.12.1.spdx` и
`DocumentNamespace` совпадают с `ExternalDocumentRef` из колеса Essentials.
Ссылка на Shiboken в том же файле также разрешается по SHA-1 в документ
из второго колеса. HTTP 404 у URI `qt.io/spdxdocs/…` не препятствует
получению документов из установочных архивов.
[Пакеты Qt Online Installer](https://download.qt.io/online/qtsdkrepository/mac_x64/desktop/qt6_6121/qt6_6121/qt.qt6.6121.clang_64/) ·
[Формат SBOM Qt](https://doc.qt.io/qt-6.12/sbom.html)

| Модуль | SHA-256 установочного архива | SHA-1 `ExternalDocumentRef` Essentials |
|---|---|---|
| `qtbase` | `e62976c77ce878b1aa04eac204a5e77eafe08cba7aae7fbf545f00b7df12978c` | `65290f9dfa9c6970efb2a47e7ee84d54615d499b` |
| `qtsvg` | `ea786535052c13deea2a54124572df363a5c29d4de0908995f13ce2130df3860` | `5656724a4de17501735c7385759721435edc57f6` |
| `qttools` | `779177796274ab02f296dfed1b79bb1cb78ef6e678ba156c04b6bf48673f4bec` | `293232dc48f4b46ad6282cac1fbbe3a948c1cd34` |
| `qttranslations` | `9a7ad0eafc1d81580d1bf13cbc722560a850f3fb266bee04dcafb4dea9219bd9` | — |

Восемь Qt Mach-O из установочных архивов совпали с колесом и DMG
по ARM64 `LC_UUID` и SHA-256 всех 168 секций с файловыми данными.
У целых файлов Installer и колеса разные байты. SHA-1 целых Mach-O из установщика также расходятся с
`FileChecksum` в QtBase/QtSvg SPDX. Поэтому бинарное сопоставление
опирается на UUID и наблюдаемые секции, а документарное сопоставление
опирается на SHA-1 самих SPDX. `qtbase_ru.qm` из Installer совпадает
побайтово с колесом и DMG, SHA-256
`3da6605668f9178d11a838c4515478084dcfb4f9cf22f99d7a92b492db9c224b`.
QtTools согласуется со ссылкой из колеса и используется для проверки
воспроизведения перевода. Бинарники QtTools в DMG отсутствуют.

| Mach-O | ARM64 `LC_UUID` |
|---|---|
| QtCore | `5a81f078-cc3c-3bbb-a8c8-d7ef906a2c36` |
| QtDBus | `852efc24-ae5c-3abd-bc4f-0653e85c5a0f` |
| QtGui | `4273eb66-4e87-3f30-b39e-8604c19d40bc` |
| QtNetwork | `d97d03f2-39c3-352e-9f63-fc4256bec865` |
| QtSvg | `01f75618-378f-3919-883b-a8b2d81d95a1` |
| QtWidgets | `51e9eff1-0a52-314b-a567-b2d35a73734b` |
| `libqcocoa.dylib` | `ca63b95b-b829-3549-9883-f358ebdea4b6` |
| `libqmacstyle.dylib` | `bd78140c-00ee-315c-9491-83e38e5cac13` |

## Ревизии, Coin и конфигурация

| Поставка | Ревизия и основание | Coin и Gerrit |
|---|---|---|
| QtBase | `5af1a37e31a869cd6eb8a73d82e2c71a450e6634`, полный SHA в SPDX Installer и совпадающий `.tag` архива | [Coin 1794833065](https://testresults.qt.io/coin/api/integration/1794833065) · [Gerrit 789186](https://codereview.qt-project.org/c/qt/qtbase/+/789186/1) |
| QtSvg | `ce2d9787bf7c6e4d9ab79b33b99ebbcfec7aef00`, полный SHA в SPDX Installer и совпадающий `.tag` архива | [Coin 1794853904](https://testresults.qt.io/coin/api/integration/1794853904) · [Gerrit 789303](https://codereview.qt-project.org/c/qt/qtsvg/+/789303/2) |
| PySide6 и Shiboken | `64a6b68ee0c82fe10e73235113f6362593c33a9a`, ревизия запуска Coin и тега. Порядок файлов обоих колёс совпадает с журналом. SHA-256 выходных файлов Coin не опубликованы. | [Coin 1795770904](https://testresults.qt.io/coin/api/integration/1795770904) · [Тег v6.12.1](https://code.qt.io/cgit/pyside/pyside-setup.git/tag/?h=v6.12.1) · [Gerrit 793192](https://codereview.qt-project.org/c/pyside/pyside-setup/+/793192/4) |

Задача PySide 1795770904 содержит сборку `macos-universal-on-arm64` с
ключом `8302948995f518e5ff3532096eeba9c4f6d35cef`. Она началась
27 ноября в 09:14:32 UTC. SPDX из колёс Shiboken и Essentials датированы
09:18:39 и 09:18:54 UTC. Журнал PySide фиксирует получение из Coin
конкретных сборок QtBase `4922086584a0476d4d67ea6af89ade1c2fd6bc48`
и QtSvg `a01ce9f59b2e0cf5f012e249918f3246058e6176`.
Журналы доступны по пути запуска `storagePath` из записи Coin
(`build_<id>`). Путь с суффиксом `/Build` обозначает work item.

| Журнал | Запуск | Сверка |
|---|---|---|
| [PySide6 и Shiboken](https://testresults.qt.io/logs/pyside/pyside-setup/612082d3f8484dc82ecd7764106b41bf0b9fdc39/MacOSMacOS_26arm64MacOSMacOS_26x86_64-arm64Clangqtci-macos-26-arm-105-b8197aGenerateSBOM_Packaging_Sccache_UseConfigure_VerifySBOM_WarningsAreErrors/8302948995f518e5ff3532096eeba9c4f6d35cef/build_1795770933/log.txt.gz) | `build_1795770933` | Строки 742, 24837, 24993–25058 и 32207–35091. Команды сборки и `create_wheels.py`, имена колёс и списки записей ZIP. |
| [QtBase](https://testresults.qt.io/logs/qt/qtbase/08185504bc49482d6d7a45b0ebf19be1262b8f08/MacOSMacOS_26arm64MacOSMacOS_26x86_64-arm64Clangqtci-macos-26-arm-105-b8197aGenerateSBOM_Packaging_Sccache_UseConfigure_VerifySBOM_WarningsAreErrors/4922086584a0476d4d67ea6af89ade1c2fd6bc48/build_1794834832/log.txt.gz) | `build_1794834832` | Строки 153, 457–458, 932–1136. Checkout, параметры сборки и фактические возможности QtBase. |
| [QtSvg](https://testresults.qt.io/logs/qt/qtsvg/520a90914dbe8e53f5e7f83c7072a332c820d334/MacOSMacOS_26arm64MacOSMacOS_26x86_64-arm64Clangqtci-macos-26-arm-105-b8197aGenerateSBOM_Packaging_Sccache_UseConfigure_VerifySBOM_WarningsAreErrors/a01ce9f59b2e0cf5f012e249918f3246058e6176/build_1794854387/log.txt.gz) | `build_1794854387` | Строки 153, 460, 493, 523. Checkout, `qt-configure-module`, системный zlib и время конфигурации. |

Упорядоченный список записей ZIP совпадает с `adding …` в журнале
целиком, 2 883 в Essentials и 64 в Shiboken. Метка `__build_date__`
в обоих колёсах лежит в интервале найденного запуска. CPython 3.13.7 и
setuptools 78.1.0 совпадают с журналом. Публичные адреса выходных
архивов `artifacts.tar.zst` вернули HTTP 404. Журнал фиксирует внутреннюю
выгрузку и оставляет открытым вопрос о SHA-256 выгруженных колёс и их
публикации в PyPI.

В метаданных нужного профиля Coin перечислены `-nomake examples -release
-force-debug-info -separate-debug-info -headersclean -framework`,
`CMAKE_OSX_ARCHITECTURES="x86_64;arm64"`, `GenerateSBOM` и
`VerifySBOM`. Установочные `mkspecs/qconfig.pri` и `qmodule.pri`
указывают SDK 26.0, AppleClang 17.0.0, deployment target 14.4, shared
frameworks, системный zlib, динамическое разрешение DBus и отключённый
zstd в Qt. Экспортированные CMake targets маркированы RelWithDebInfo.
Заголовки `qtcore-config_p.h` и `qtgui-config_p.h` подтверждают
вендорные PCRE2, FreeType, HarfBuzz, libpng и JPEG. Для QtNetwork
доступ к OpenSSL настроен через загрузку во время выполнения, а
TLS-плагины Qt в DMG отсутствуют. Отдельный OpenSSL в DMG относится
к runtime CPython.

Журналы Qt подтверждают checkout указанных ревизий, Xcode с SDK 26.0,
AppleClang 17.0.0.17000319, CMake 4.3.2, отключённый Vulkan и выключенные
тесты. Журнал PySide содержит `setup.py build --standalone --unity
--build-tests --log-level=verbose --limited-api=yes
--macos-arch='x86_64;arm64' --compiler-launcher=sccache --sbom
--qtpaths=… --package-timestamp=1795771034`, CPython 3.13.7 и NumPy
2.4.6. Строки `patching file configure` относятся к подготовке
интерпретатора CPython. Применённые к деревьям Qt и PySide изменения
после checkout по-прежнему требуют подтверждения поставщика.

В тег входят изменения `93e71260cc656e3e08b806d29b68bd507d4a2dee`
для вложения SPDX и `1aa374073f506c3729526b5d4ba94bada76c0f12`
для включения SBOM в Coin. На Jira [PYSIDE-3366](https://qt-project.atlassian.net/browse/PYSIDE-3366)
описывает этот механизм. [Gerrit 747062/11](https://codereview.qt-project.org/c/pyside/pyside-setup/+/747062/11)
из письма Qt Group относится к разработке механизма. [PYSIDE-3550](https://qt-project.atlassian.net/browse/PYSIDE-3550)
посвящён Windows x64. Поиск Jira по префиксам обоих SHA-256 результатов
не дал. Письмо Qt Group от 25 октября касается колёс 6.11.0. Для 6.12.1
использованы собственные артефакты и записи. [История SBOM в теге](https://code.qt.io/cgit/pyside/pyside-setup.git/log/?qt=grep&q=SBOM&h=v6.12.1) ·
[Письмо о 6.11.0](https://www.mail-archive.com/pyside@qt-project.org/msg03209.html)

## Сторонний код и атрибуции

| Где | Доказательства из SPDX Qt и бинарников | Лицензии и уведомления |
|---|---|---|
| QtCore | Вендорные PCRE2 10.49 и SLJIT из поставки PCRE2. Атрибуции Core перечисляют UCD 36, CLDR 48.2, tl::expected `41d3e1f`, SipHash, BLAKE2, MD4, MD5, SHA-1, Keccak и SHA-3 endian, SHA из RFC 6234, TinyCBOR 7.1, диспетчер CF, Double Conversion 3.4.0, easing, forkfd и Apache Tika MIME Types `c297247`. | PCRE2 BSD-3-Clause с исключением, SLJIT BSD-2-Clause, Unicode-3.0, MIT, BSD-2-Clause, BSD-3-Clause, CC0, public-domain notice SHA-1, Apache-2.0. Точные выражения и версии приведены по компонентам в SPDX. |
| QtGui | Вендорные FreeType 2.15.0, HarfBuzz-NG 15.1.0 и libpng 1.6.59. Диагностическая строка подтверждает MD4C, версию 0.6.0 указывает SPDX. Атрибуции Gui включают OpenGL/ES headers, grayraster, smooth scaling, X server helper, AGLFN, XSVG, Emoji Segmenter, WebGradients и ICC sRGB. | FreeType License с отдельным уведомлением и условиями Zlib, BDF и PCF, HarfBuzz/MD4C MIT, libpng `Libpng AND libpng-2.0`. Для встроенного вспомогательного кода действуют его BSD/MIT, Imlib2, X11/HPND, Apache-2.0 и ICC-условия по SPDX. |
| QtNetwork и QtDBus | QtNetwork содержит части libpsl `664f3dc` и данные PSL `e452c70` по проверке DAFSA. У QtDBus атрибуция заголовков libdbus 1.13.12 и динамическое разрешение `libdbus-1`. | BSD-3-Clause и MPL-2.0 для libpsl и PSL. Для заголовков DBus применим вариант AFL-2.1 из двойного лицензирования, текст присутствует в QtBase-атрибуциях. |
| QtWidgets, QtSvg, плагины | SPDX QtWidgets, QtSvg и QMacStylePlugin не добавляют отдельных вендорных библиотек для этих целей. QtSvg использует системный zlib и динамически QtGui/QtCore. У Cocoa есть отдельная атрибуция исходного кода. | LGPLv3 для Qt, BSD-3-Clause для соответствующего кода Cocoa. |
| Shiboken | SPDX указывает сборочные заголовки NumPy 2.4.6. Диагностика `_ARRAY_API is not PyCapsule object` и другие строки из `generate_numpy_api.py` присутствуют в `libshiboken6`. Это подтверждает включение кода C API из сгенерированных заголовков. | В DMG PR №8 нет уведомления и текста BSD-3-Clause NumPy. Оба добавлены в ресурсы для следующей упаковки. Исходный архив NumPy добавлен в манифест. [Генератор](https://github.com/numpy/numpy/blob/v2.4.6/numpy/_core/code_generators/generate_numpy_api.py) · [Текст лицензии](../packaging/macos/licenses/NumPy-2.4.6.txt) |

Запись о вендорном libjpeg-turbo 3.2.1 ведёт к `QJpegPlugin`, которого
нет в DMG. QtGui ссылается на ImageIO. В профиле QtBase выключен
Vulkan. D3D12 MiniEngine относится к Windows-бэкенду. Оба упоминания
в SPDX имеют `FilesAnalyzed: false`. Само присутствие записи в SPDX
не подтверждает включение кода в macOS ARM64. Аналогично `DEPENDS_ON` для
атрибуций исходного кода не доказывает наличие каждой функции после
линковки. Нужен эффективный список объектов или link map для
исчерпывающей проверки. Широкое приложение с атрибуциями из PR №8
содержит тексты для наблюдаемых FreeType, HarfBuzz, libpng, PCRE2,
DBus, Cocoa и PSL. Для оставшихся условных атрибуций и сторонних
входов генерации проверка полноты открыта.
[Тексты в пакете](../packaging/macos/licenses/QtBase-6.12.1-third-party.txt) ·
[Лицензии Qt](https://doc.qt.io/qt-6.12/licensing.html) ·
[Лицензии Qt for Python](https://doc.qt.io/qtforpython-6/licenses.html)

Журнал QtBase дополнительно показывает фактические команды линковки
QtCore (строка 3108), QtNetwork (4260), QtDBus (4463), QtGui (6314),
QtWidgets (7891), QMacStyle (8057) и Cocoa (8093). В QtCore переданы
архив PCRE2 и объекты Double Conversion. В QtGui переданы объекты
MD4C и grayraster, архивы FreeType, HarfBuzz и libpng и системный
ImageIO. В команду QtGui не входят объекты JPEG, D3D12 и Vulkan.
Журнал QtSvg показывает команду линковки в строке 698. Команды
определяют входы линковщика и оставляют открытым вопрос отбора
частей статических архивов.

Журнал Coin указывает входное колесо `numpy-2.4.6-cp313-cp313-macosx_14_0_arm64.whl`.
SHA-256 скачанного колеса совпал с PyPI
`043191bfa8eab18c776647b62723ac9dddece59743b13f49b2016094129c2b3f`.
Сгенерированный `__multiarray_api.h` содержит наблюдаемые в Shiboken
строки импорта C API. Локальная трассировка `clang++ -M` для
`numpy/arrayobject.h` через Python 3.13 перечислила 14 заголовков NumPy.
Заголовки libdivide и random отсутствуют в этой цепочке, а библиотеки
NumPy и BLAS отсутствуют в пакете. Текст в ресурсах совпадает с
лицензией исходного архива NumPy и началом лицензии колеса. Вывод
относится к этому скомпилированному коду заголовков. [NumPy на PyPI](https://pypi.org/project/numpy/2.4.6/#files)

## Полнота исходников

Проверены SHA-256 всех семи файлов [манифеста](../packaging/macos/lgpl-sources.json).
Отдельные REUSE `*.source.spdx` из установочных пакетов совпали по
SHA-1 содержимого с 23 252 файлами архива QtBase, 634 файлами QtSvg и
5 724 файлами QtTools. Для каждого архива отдельно расхождение хеша
пришлось на `.tag`, который в официальном архиве указывает на
релизный коммит. Дополнительно в исходных архивах отсутствуют
38, 9 и 15 служебных файлов Git, перечисленных в REUSE. При необходимости
они доступны в Git по зафиксированным ревизиям.
В архиве PySide совпали все 4 741 пути файлов и их содержимое с Git-снимком
коммита `64a6b68e…`. На трёх путях выпуск содержит обычные файлы с
содержимым целей ссылок из Git. Это подтверждает происхождение исходного
архива. Привязка этого дерева к выходу сборочной задачи по-прежнему
требует доказательства. [Git-снимок](https://codeload.github.com/qtproject/pyside-pyside-setup/tar.gz/64a6b68ee0c82fe10e73235113f6362593c33a9a)

Все указанные в SPDX пути `/src_dir/` для восьми нативных файлов Qt найдены
в архивах QtBase/QtSvg. У bindings остаются пути к сгенерированным C++
обёрткам. Два пути Shiboken `embed/signature_bootstrap_inc.h` и
`embed/signature_inc.h` записаны в SPDX как исходные, но
`libshiboken/CMakeLists.txt` создаёт их из `embedding_generator.py`,
`signature_bootstrap.py` и файлов `shibokensupport`, входящих в архив.
Путь без собственной сборки Qt открыт, если Qt Group подтвердит
соответствие архивов выходным артефактам, сообщит о правках и предоставит
недостающие сценарии или точные входы генерации и упаковки. В открытом
доступе найдены команды из журналов и исходные генераторы. Остаются
проверка полноты фактического дерева и входов, список объектов
в спорных целях и граница обработки между сборкой и публикацией.
Полный комплект Corresponding Source пока не установлен. Для GPLv3 §1
важна доступность исходной формы, входов и сценариев для изменения и
повторной сборки. Хеши выходных файлов или подтверждение производителя
помогут установить, к какой поставке относится этот комплект.
[Запрос к Qt Group](QT_PROVENANCE_REQUEST.md) ·
[Порядок поставки исходников](LGPL_SOURCES.md) ·
[GPLv3 §1 и §6](https://www.gnu.org/licenses/gpl-3.0.html)

Локальные копии официальных SPDX, сводки Coin, проверенные входные
архивы и их `SHA256SUMS` находятся в
`dist/macos-distribution-audit/evidence/qt-provenance-6.12.1`.
