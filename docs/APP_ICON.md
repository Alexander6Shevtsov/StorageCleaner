# Иконка приложения

- `assets/app_icon.png` используется Qt и Tkinter при запуске из исходников. Путь определяется относительно модуля `app_resources.py`, поэтому рабочая директория может быть любой.
- Qt задаёт иконку для `QApplication` и основного окна. При запуске через Cocoa он также передаёт PNG в AppKit для Dock. Tkinter передаёт один PNG в `wm iconphoto -default`. В Aqua поддерживаемые версии Tk используют его и как иконку приложения в Dock. Отображение зависит от GUI-бэкенда и способа запуска Python. [Документация Tk](https://www.tcl-lang.org/man/tcl9.0.2/TkCmd/wm.html)
- При отсутствующем или нечитаемом PNG интерфейс запускается с иконкой, доступной по умолчанию.

Для будущей сборки macOS разместите PNG в `Contents/Resources/assets/app_icon.png`, а ICNS в `Contents/Resources/app_icon.icns`. Укажите `app_icon.icns` в ключе `CFBundleIconFile` файла `Info.plist`. Для исполняемого файла в `Contents/MacOS` загрузчик ищет PNG в ресурсах пакета перед поиском рядом с исходниками.
