# Замена библиотек LGPL в StorageCleaner для macOS

Пакет использует Qt, PySide6 и Shiboken по LGPLv3. Пользователь вправе
изменять эти библиотеки для собственного применения и выполнять
обратную разработку для отладки таких изменений. MIT применяется к
собственному коду StorageCleaner. [LGPLv3 §4](https://www.gnu.org/licenses/lgpl-3.0.html)

Эта инструкция описывает предполагаемую локальную замену, не подтверждает
полную заменяемость текущей или будущей подписанной поставки. Исторический
эксперимент с маркером qVersion() относился к PR №8, а не к контролю 40478fa.

Понадобятся Apple Silicon, macOS 26 или новее и инструменты
`codesign`, `lipo`, `otool` и `install_name_tool`.
Начните с ABI-совместимой версии той же библиотеки для ARM64 и
совместимой версии macOS. Для source-level замены используйте
[исходники и конфигурацию](LGPL_SOURCES.md). Сохраняйте экспортируемые
символы, Qt private ABI для связанных модулей и плагинов, CPython
Limited API для bindings и `6.12` SOVERSION PySide6/Shiboken.
Если изменение затрагивает private ABI, пересоберите связанные модули
и плагины вместе. Важно: `QtCore.abi3.so` содержит Qt-owned статические
Darwin permission handlers Bluetooth, Calendar, Camera, Contacts и
Microphone; его необходимо охватить тестом замены и релинковки.
Сгенерированные bindings, typesystems, совместимые libpyside6 и Shiboken
входят в проверяемую цепочку. Не достаточно заменить только QtCore.framework.

1. Скопируйте пакет в отдельный доступный на запись каталог.

   ```bash
   work="$(mktemp -d)"
   app="$work/StorageCleaner.app"
   ditto "/path/to/StorageCleaner.app" "$app"
   ```

2. Найдите реальный Mach-O. Например, для QtCore это файл
   `Contents/Frameworks/PySide6/Qt/lib/QtCore.framework/Versions/A/QtCore`.
   Ссылки `Versions/Current`, `QtCore.framework/QtCore` и верхнеуровневая
   ссылка `Contents/Frameworks/QtCore` должны указывать на этот файл.
   Qt-плагины находятся под `PySide6/Qt/plugins`, bindings в
   `Contents/Frameworks/PySide6`, Shiboken в `Contents/Frameworks/shiboken6`.

   ```bash
   framework="$app/Contents/Frameworks/PySide6/Qt/lib/QtCore.framework"
   binary="$framework/Versions/A/QtCore"
   replacement="/path/to/modified/QtCore"
   lipo -archs "$replacement"
   otool -D "$binary" "$replacement"
   otool -L "$binary" "$replacement"
   otool -l "$binary" "$replacement"
   ```

   У QtCore идентификатор `@rpath/QtCore`. У bindings и плагинов
   проверьте имена зависимостей относительно `@rpath`, `@loader_path`
   и `@executable_path`. Если значения расходятся, приведите их к
   эквивалентным значениям исходного пакета через
   `install_name_tool -id`, `-change` и `-rpath` перед подписанием.
   Проверьте отсутствие ссылок на каталог сборки или установку Qt вне
   пакета. Для QtCore с совместимым бинарником достаточно заменить
   целевой Mach-O, сохранив остальную структуру framework.

3. Подпишите изменённые вложенные компоненты изнутри наружу, затем
   приложение. Для отдельного dylib, binding или плагина вместо пути
   framework передайте путь его Mach-O. ARM64 требует валидной подписи
   исполняемого кода. Локальная ad-hoc-подпись не требует сертификата.

   ```bash
   cp "$replacement" "$binary"
   codesign --force --sign - "$framework"
   codesign --force --sign - "$app"
   codesign --verify --deep --strict --verbose=2 "$app"
   "$app/Contents/MacOS/StorageCleaner"
   ```

4. Для проверки используйте отдельную тестовую папку с дубликатами и ZIP.
   Откройте настройки, проверьте наблюдаемый эффект изменения,
   запустите сканирование и экспортируйте JSON и Markdown в новые файлы.

Смена подписи меняет идентичность пакета и лишает модифицированную
копию исходного доверия Developer ID и нотариального билета. Gatekeeper
и SIP для локальной проверки остаются включёнными. Для будущей
нотарифицированной поставки нужны отдельные испытания изменённой копии
и проверка условий LGPL. Developer ID, Hardened Runtime и Library
Validation не отменяют права LGPL; нельзя считать обход Gatekeeper
или отключение SIP приемлемым способом замены. Начать с Library
Validation включённой. Проверить обычную установку исходного подписанного
пакета и легальную процедуру реконструкции/установки изменённого пакета
без доступа к приватному ключу разработчика. Не обещать применимость
§4(d)(1), пока этот сценарий не пройден; для §4(d)(0) требуется
Minimal Corresponding Source и Corresponding Application Code.
[Исторический аудит](https://github.com/Alexander6Shevtsov/StorageCleaner/blob/64ed0766512afc26d243a2084d9c4e45c8b13559/docs/DISTRIBUTION_COMPLIANCE.md)

## Профиль пересборки приложения из исходников

Подготовительный комплект §4(d)(0): `docs/LGPL_USER_REBUILD.md`
и `docs/LGPL_USER_REBUILD.en.md` в исходном комплекте. Это отдельный пользовательский профиль
с собственным lock и явной маркировкой provenance, а не изменение
релизной сборки. Статические проверки не заменяют реальную проверку
совместимости и запуска; запуск пересборки на данном этапе не разрешён.
