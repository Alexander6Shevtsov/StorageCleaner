# Собственная сборка Qt 6.12.1 для macOS ARM64

Вариант для будущего пакета StorageCleaner 1.0.0 при отсутствии полного
комплекта исходников для колёс PyPI. Оценка относится к shared-сборке
по LGPLv3 из верифицированных архивов. Компиляция и установка инструментов
в ходе аудита не выполнялись. [Манифест исходников](../packaging/macos/lgpl-sources.json) ·
[Сборка Qt на macOS](https://doc.qt.io/qt-6.12/macos-building.html) ·
[Сборка Qt for Python](https://doc.qt.io/qtforpython-6/building_from_source/index.html)

## Состав и совместимость

1. Собрать QtBase 6.12.1 в виде shared frameworks ARM64 с QtCore, QtDBus,
   QtGui, QtNetwork и QtWidgets, плагинами Cocoa и macOS Style. Собрать
   QtSvg с тем же компилятором и тем же префиксом Qt, через
   `qt-configure-module`. Включить `-sbom` при конфигурировании Qt и
   сохранить `config.summary`, CMake cache, команды линковки и
   полученные SPDX. Вендорные PCRE2, HarfBuzz, FreeType, libpng и
   системный zlib соответствуют наблюдаемому профилю. Поддержку
   необязательных кодеков, TLS, DBus и иных возможностей определить
   при предварительном конфигурировании по фактическим зависимостям.
   [Параметры Qt configure](https://doc.qt.io/qt-6.12/configure-options.html) ·
   [SBOM Qt](https://doc.qt.io/qt-6.12/sbom.html)
2. Собрать Shiboken runtime, совместимый генератор Shiboken и PySide6
   из одного дерева `pyside-setup`. Первый кандидат для
   `--module-subset` — `Core,DBus,Gui,Network,Svg,Widgets,Test`.
   Binding `QtTest` нужен для тестов StorageCleaner. Версии Qt,
   deployment target и ABI должны совпадать у всех нативных
   компонентов. Сохранить Limited API для обеих поддерживаемых версий
   CPython, генератор и его входы, в том числе типы, Qt headers и
   Python-файлы для встраиваемых сигнатур. QtTools нужен для
   `lrelease`. Исходник перевода берётся из QtTranslations. Точная
   минимальная конфигурация QtTools и PySide требует пробы CMake.
3. Собрать колёса локально и использовать отдельный профиль окружения
   упаковки с проверенными SHA-256 локальных колёс. Проверить, какие
   файлы включает `--standalone` и что подхватывает PyInstaller, в том
   числе загрузку `@rpath`, framework symlinks, точные имена
   дистрибутивов для `importlib.metadata`, два плагина и перевод.
   Опубликованные хеши PyPI из текущего lock-файла относятся к исходному
   DMG. [Параметры PySide](https://doc.qt.io/qtforpython-6/building_from_source/index.html) ·
   [Текущая спецификация пакета](../packaging/macos/StorageCleaner.spec)
4. Проверить фактический минимум macOS 26.0 по `LC_BUILD_VERSION`
   всего пакета и запуск на минимально поддерживаемой системе.
   Выполнить полный набор тестов приложения под CPython 3.14.10. Проверить
   нативные Cocoa и macOS Style, SVG, перевод, сканирование и экспорт
   в замороженном приложении. Собрать изменённую библиотеку из ранее
   зафиксированных исходников и повторить замену на кандидате для
   доставки. [Сборка приложения](MACOS_BUILD.md) ·
   [Замена LGPL-библиотек](LGPL_RELINKING.md)

## Инструменты и ресурсы

| Вход | Что известно |
|---|---|
| Apple Silicon, Xcode и SDK | Сейчас доступны Xcode 27.2 и macOS SDK 27.2. Поставщик Qt использовал SDK 26.0. Для воспроизведения новой сборки зафиксировать один Xcode/SDK, deployment target и архитектуру. Проверить поддерживаемую Qt конфигурацию и разницу с используемым SDK. |
| CMake, Ninja, Git | Qt требует CMake 3.25 или новее и Ninja. CMake и Ninja в текущем PATH отсутствуют. Для standalone-колёс нужны также зафиксированные Python build requirements PySide и инструменты упаковки. |
| LLVM/libclang | Документация Qt for Python указывает версии 16–22 и рекомендует 18+. В Xcode есть `libclang.dylib`. Наличие совместимого CMake-пакета LLVM/Clang, заголовков и нужных библиотек не подтверждено. На этапе подготовки проверить выбранный ARM64 LLVM/Clang и `CLANG_INSTALL_DIR`/CMake-пути. |
| Сторонние входы | QtBase содержит наблюдаемые вендорные зависимости. Пробой конфигурации проверить системный zlib, OpenSSL при сохранении его поддержки, пути заголовков NumPy 2.4.6 для сохранения соответствующих возможностей Shiboken, а также утилиты генерации SBOM. Исключить случайный подбор библиотек из окружения и сохранить хеши всех скачанных входов. |
| Место на диске | Пять архивов Qt и PSL занимают около 81 MiB, архив NumPy ещё около 20 MiB. Сумма размеров распакованных обычных файлов Qt около 375 MiB. Рабочий резерв для двух чистых ARM64-сборок, временных объектов, генерации bindings, SDK-инструментов и staging — 25–40 GiB. Это оценка без компиляции. Сборка LLVM из исходников в этот резерв не входит. На диске при проверке доступно 404 GiB. |

Сложность средняя для QtBase/QtSvg и выше для PySide/Shiboken. Основные
источники неопределённости — подбор libclang, генерация bindings,
конфигурация QtTools и перенос shared frameworks в формат PyInstaller.
Пакет ARM64 устраняет необходимость в компиляции второго среза.

Для воспроизводимости сохранить хеши архивов и инструментов,
флаги, переменные сборки, CMake cache, список объектов, входы
генераторов, правила упаковки и логи. Зафиксировать пути сборки,
локаль и даты генерируемых файлов. Повторить чистую сборку в двух
рабочих каталогах, сравнить SHA-256 неподписанных колёс,
Mach-O секции и SBOM. Различия из-за путей, UUID и подписей
исследовать отдельно. Побайтовая воспроизводимость и совместимость
нового пакета требуют практического подтверждения.

К новому пакету приложить соответствующие исходники с патчами,
входами генерации и сценариями сборки/установки, тексты LGPLv3/GPLv3,
применимые сторонние лицензии и copyright/NOTICE, включая исходный
PSL. Новый SBOM строится по реально полученному пакету.
[Исходники и доступ получателя](LGPL_SOURCES.md) ·
[Матрица требований](DISTRIBUTION_COMPLIANCE.md)

## Воспроизводимый запуск

Путь с официальными колёсами остаётся возможным, если Qt Group подтвердит
соответствие исходников и предоставит недостающие входы. Промежуточный
вариант — собрать только PySide6/Shiboken с Qt SDK из Installer. Он требует
отдельного подтверждения полноты исходников самой сборки Qt.
[Доказательства и пробелы](QT_PROVENANCE.md#полнота-исходников)

### Подготовка

Для новой сборки зафиксируйте Xcode 27.2 (27B52) и SDK 27.2,
CMake 4.3.2, Ninja 1.13.1 и публичный архив Qt LLVM/libclang 20.1.3
для macOS universal. Используйте CPython 3.13.15 для генерации bindings
и CPython 3.14.10 для упаковки приложения. SDK, Ninja и LLVM в этом
профиле выбраны для новой сборки. Журнал Coin описывает другой профиль.
[Qt на macOS](https://doc.qt.io/qt-6.12/macos.html) ·
[CMake 4.3.2](https://github.com/Kitware/CMake/releases/tag/v4.3.2) ·
[Ninja 1.13.1](https://github.com/ninja-build/ninja/releases/tag/v1.13.1) ·
[Архив LLVM](https://download.qt.io/development_releases/prebuilt/libclang/libclang-release_20.1.3-based-macos-universal.7z.mirrorlist)

Перед первым прогоном сохраните URL, версии и SHA-256 файлов
инструментов в `toolchain.sha256`. Для `-openssl-runtime` подготовьте
локальный ARM64-префикс [OpenSSL 3.5.4](https://github.com/openssl/openssl/releases/tag/openssl-3.5.4)
из исходников с зафиксированным хешем, командой
`./Configure darwin64-arm64-cc shared no-tests --prefix="$QT_OPENSSL_ROOT"`,
затем `make -j4` и `make install_sw`. Этот префикс нужен при сборке Qt.
В приложение входят библиотеки OpenSSL из штатного CPython по прежней
схеме. Сохраните их раздельные происхождение и атрибуции.

Подготовьте `wheelhouse` и `pyside-tools.lock` из `requirements.txt`
и `requirements-sbom.txt` архива PySide. Зафиксируйте все разрешённые
версии и SHA-256, в том числе NumPy 2.4.6 для CPython 3.13 ARM64.
Проверьте хеши перед повторным запуском и используйте
`--no-index --require-hashes`. В отчёте сборки запишите
`xcodebuild -version`, `xcrun --show-sdk-version`, `cmake --version`,
`ninja --version`, версии Python и выходные хеши. На повторных прогонах
сохраняйте этот же набор входов.

### Конфигурация и сборка

В Bash из корня StorageCleaner задайте `QT_BUILD_ROOT` новым абсолютным
путём без пробелов, `QT_LLVM_ROOT` префиксом с CMake-пакетом Clang
и `QT_OPENSSL_ROOT` префиксом OpenSSL. Добавьте зафиксированные CMake
и Ninja в PATH. Заранее положите в рабочий каталог подготовленные
`wheelhouse` и `pyside-tools.lock`.

```bash
set -euo pipefail
repo_dir="$PWD"
root="${QT_BUILD_ROOT:?}"
jobs=4
tool_python="/Library/Frameworks/Python.framework/Versions/3.13/bin/python3.13"
export LC_ALL=C TZ=UTC PYTHONHASHSEED=0 MACOSX_DEPLOYMENT_TARGET=26.0
export CMAKE_GENERATOR=Ninja
export DEVELOPER_DIR="/Applications/Xcode.app/Contents/Developer"
export SDKROOT="$(xcrun --sdk macosx --show-sdk-path)"
export LLVM_INSTALL_DIR="${QT_LLVM_ROOT:?}"
prefix="$root/qt-install"
src="$root/src"
bld="$root/build"
mkdir -p "$src" "$bld"/{qtbase,qtsvg,qttools} "$root/evidence"
"$tool_python" "$repo_dir/packaging/macos/fetch_lgpl_sources.py" "$root/archives"
"$tool_python" "$repo_dir/packaging/macos/fetch_lgpl_sources.py" --verify-only "$root/archives"
for module in qtbase qtsvg qttools qttranslations pyside-setup; do
  tar -xf "$root/archives/$module-everywhere-src-6.12.1.tar.xz" -C "$src"
done
"$tool_python" -m venv "$root/pyside-env"
py="$root/pyside-env/bin/python"
"$py" -m pip --isolated install --no-index --require-hashes \
  --find-links "$root/wheelhouse" -r "$root/pyside-tools.lock"

cd "$bld/qtbase"
"$src/qtbase-everywhere-src-6.12.1/configure" -opensource -confirm-license \
  -release -shared -framework -prefix "$prefix" -nomake examples -nomake tests \
  -qt-pcre -qt-freetype -qt-harfbuzz -qt-libpng -system-zlib \
  -dbus-runtime -openssl-runtime -no-vulkan -no-zstd -sbom -- \
  -DCMAKE_OSX_ARCHITECTURES=arm64 -DCMAKE_OSX_DEPLOYMENT_TARGET=26.0 \
  "-DOPENSSL_ROOT_DIR=${QT_OPENSSL_ROOT:?}" \
  "-DQT_SBOM_PYTHON_INTERP=$py" -DQT_GENERATE_SOURCE_SBOM=ON \
  -DQT_INSTALL_CONFIG_INFO_FILES=ON -DCMAKE_EXPORT_COMPILE_COMMANDS=ON \
  2>&1 | tee "$root/evidence/qtbase-configure.log"
cmake --build . --parallel "$jobs" --verbose 2>&1 | tee "$root/evidence/qtbase-build.log"
cmake --install .

cd "$bld/qtsvg"
"$prefix/bin/qt-configure-module" "$src/qtsvg-everywhere-src-6.12.1" -- \
  -DQT_BUILD_TESTS=OFF -DQT_GENERATE_SBOM=ON -DQT_GENERATE_SOURCE_SBOM=ON \
  -DQT_INSTALL_CONFIG_INFO_FILES=ON -DCMAKE_EXPORT_COMPILE_COMMANDS=ON \
  2>&1 | tee "$root/evidence/qtsvg-configure.log"
cmake --build . --parallel "$jobs" --verbose 2>&1 | tee "$root/evidence/qtsvg-build.log"
cmake --install .

cd "$bld/qttools"
"$prefix/bin/qt-configure-module" "$src/qttools-everywhere-src-6.12.1" -- \
  -DQT_BUILD_TESTS=OFF -DFEATURE_linguist=ON -DFEATURE_qdoc=OFF \
  -DFEATURE_designer=OFF -DFEATURE_assistant=OFF
cmake --build . --target lrelease --parallel "$jobs" --verbose
lrelease="$(find "$bld/qttools" -type f -name lrelease -perm -100 -print -quit)"
test -x "$lrelease"
mkdir -p "$prefix/translations"
"$lrelease" "$src/qttranslations-everywhere-src-6.12.1/translations/qtbase_ru.ts" \
  -qm "$prefix/translations/qtbase_ru.qm"

cd "$src/pyside-setup-everywhere-src-6.12.1"
"$py" setup.py build --ignore-git --standalone --limited-api=yes \
  --macos-arch=arm64 --macos-deployment-target=26.0 --qtpaths="$prefix/bin/qtpaths" \
  --module-subset=Core,DBus,Gui,Network,Svg,Widgets,Test --enable-numpy-support \
  --no-qt-tools --parallel="$jobs" --sbom --log-level=verbose \
  2>&1 | tee "$root/evidence/pyside-build.log"
wheel_stage="$(find build -type d -name package_for_wheels -print -quit)"
test -n "$wheel_stage"
"$py" create_wheels.py --build-dir="$(dirname "$wheel_stage")" \
  --no-examples --sbom --verbose 2 \
  2>&1 | tee "$root/evidence/pyside-wheels.log"
```

Команды предназначены для первого пробного запуска. Проверьте конфигурацию
QtBase до компиляции и полноту набора зависимостей bindings. QtTools
нужен для `lrelease`. Если упаковщик PySide отклонит урезанный набор
модулей из-за сопоставления targets со схемой SPDX, сохраните диагностику.
Подготовьте и зафиксируйте минимальный патч сопоставления для выбранных
targets. Сохраните реально сгенерированные SPDX.

### Приёмка

1. Возьмите из `dist/` только локальные `PySide6-Essentials` и
   `shiboken6`. Проверьте ARM64, тег `abi3`, два документа SPDX и
   совпадение `qtbase_ru.qm` в Essentials с результатом `lrelease`.
   У SDK, генератора, PySide Addons, инструментов и примеров проверяется
   отсутствие в упакованном приложении. По инвентарю также проверьте,
   что тестовые `QtTest.framework` и `QtTest.abi3.so` остались вне DMG.
2. Создайте отдельное дерево StorageCleaner и его `.venv-macos`.
   Замените в копии lock-файла только SHA-256 этих двух колёс.
   Установите набор из wheelhouse через `--no-index --require-hashes`
   и выполните `bash packaging/macos/build.sh dist/arm64-source-build`.
   Для обеих версий Python запустите 235 тестов с локальными bindings
   и проверьте лицензии, перевод, нативный запуск и замену библиотек.
3. Проверьте комплект каждого распространяемого target по CMake cache,
   командам компиляции и линковки, link map при неоднозначности,
   SBOM и файлам пакета. Дополните исходные архивы сборочными скриптами,
   патчами, входами генераторов и применимыми уведомлениями. Проверьте
   отсутствие GPL-only targets и инструментального LLVM в пакете.
   Сверьте версии и компоненты нового SBOM с его фактическими входами
   и нативными файлами. Инвентарь зависимостей текущего генератора
   задан для пакета на официальных колёсах.
   SHA-256 исходных архивов и сохранённый рецепт не подтверждают сами
   по себе заменяемость библиотек в подписанном релизе.
4. Повторите чистую сборку с тем же манифестом и четырьмя заданиями.
   Сравните состав пакета, исходники, секции Mach-O и SBOM. Оцените
   отдельно различия колёс, вызванные путями, UUID и ZIP-метаданными.
   Для первой холодной сборки резервируйте 45–120 минут и 25–40 GiB
   на два сборочных дерева. Время оценочное, фактически не замерялось.
