# StorageCleaner

[English](README.en.md) · Русский

<img src="assets/app_icon.png" alt="StorageCleaner" width="96">

[![CI](https://github.com/Alexander6Shevtsov/StorageCleaner/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/Alexander6Shevtsov/StorageCleaner/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/Python-3.13%20%7C%203.14-blue)
![Platform](https://img.shields.io/badge/Platform-macOS-lightgrey)
![License](https://img.shields.io/badge/License-MIT-green)

Настольное приложение для безопасного анализа файлового хранилища, поиска дубликатов и сравнения содержимого ZIP-архивов.

Все данные обрабатываются локально. Сканирование не удаляет и не изменяет файлы.

**Версия 1.0.0 · Python 3.13 / 3.14 · PySide6 · macOS Apple Silicon**

## Инженерные особенности

- Двухэтапный поиск точных дубликатов: группировка по размеру, затем SHA-256.
- Сравнение содержимого ZIP без извлечения файлов на диск; неоднозначные архивы исключаются из сравнения.
- Отдельное ядро анализа, модели данных, экспорт и интерфейс; фоновое выполнение через QThread.
- 235 автоматических тестов на каждой из двух версий Python по последнему локальному аудиту; CI на Push и Pull Request.
- Проверенная локальная и облачная сборка `.app` и DMG с контролем архитектуры, подписи ad-hoc и SHA-256.

[Инженерная документация](#документация) · [Статус распространения](docs/DISTRIBUTION_COMPLIANCE.md)

## Возможности

- Сканирование нескольких папок.
- Поиск дубликатов по размеру и SHA-256.
- Сравнение содержимого ZIP без распаковки на диск.
- Расчёт потенциальной экономии пространства.
- Поиск, фильтрация и сортировка результатов.
- Фоновое сканирование с отображением прогресса и отменой.
- Экспорт отчётов в JSON и Markdown без перезаписи.
- Светлая, тёмная и системная темы.
- Сохранение пользовательских настроек.

## Скриншоты

Интерфейс с демонстрационными данными. Нажмите на скриншот, чтобы открыть его в полном размере.

<table>
  <tr>
    <td width="50%" align="center">
      <a href="docs/screenshots/main-window.png"><img src="docs/screenshots/main-window.png" alt="Главный экран" width="420"></a><br>
      <strong>Главный экран</strong>
    </td>
    <td width="50%" align="center">
      <a href="docs/screenshots/storage-analysis.png"><img src="docs/screenshots/storage-analysis.png" alt="Результаты анализа хранилища" width="420"></a><br>
      <strong>Результаты анализа хранилища</strong>
    </td>
  </tr>
  <tr>
    <td width="50%" align="center">
      <a href="docs/screenshots/duplicate-groups.png"><img src="docs/screenshots/duplicate-groups.png" alt="Группы дубликатов" width="420"></a><br>
      <strong>Группы дубликатов</strong>
    </td>
    <td width="50%" align="center">
      <a href="docs/screenshots/zip-comparison.png"><img src="docs/screenshots/zip-comparison.png" alt="Сравнение ZIP-архивов" width="420"></a><br>
      <strong>Сравнение ZIP-архивов</strong>
    </td>
  </tr>
  <tr>
    <td width="50%" align="center">
      <a href="docs/screenshots/light-theme.png"><img src="docs/screenshots/light-theme.png" alt="Светлая тема" width="420"></a><br>
      <strong>Светлая тема</strong>
    </td>
    <td width="50%" align="center">
      <a href="docs/screenshots/dark-theme.png"><img src="docs/screenshots/dark-theme.png" alt="Тёмная тема" width="420"></a><br>
      <strong>Тёмная тема</strong>
    </td>
  </tr>
</table>

## Технологии

- Python 3.13 / 3.14
- PySide6 / Qt Widgets
- Tkinter / ttk
- SHA-256
- QThread / Qt Model-View
- unittest / Qt Test
- GitHub Actions

## Архитектура

| Модуль | Назначение |
|---|---|
| `app_version.py` | Единый источник версии приложения |
| `core/` | Сканирование, хеширование, анализ ZIP |
| `models/` | Модели данных |
| `services/` | Формирование и экспорт отчётов |
| `qt_ui/` | Основной интерфейс PySide6 |
| `ui/` | Резервный интерфейс Tkinter |
| `tests/` | Автоматические тесты |
| `tools/` | Диагностика и нагрузочное тестирование |
| `docs/` | Техническая документация |

## Запуск

Для запуска из исходников нужен Python 3.13 или 3.14. У закреплённых колёс
Qt технический минимум macOS 26.0. Сборка проверена на macOS 27.2.1.

Установите зависимости в виртуальном окружении:

```bash
python -m pip install -r requirements-qt.txt
```

Основной интерфейс:

```bash
python -B main_qt.py
```

Резервный интерфейс при наличии Tkinter:

```bash
python -B main.py
```

## Тестирование

GitHub Actions автоматически проверяет проект на Python 3.13 и 3.14 при Push и Pull Request.

Локальный запуск при наличии Qt и Tkinter:

```bash
python -B -W error -c 'from PySide6 import QtCore, QtGui, QtTest, QtWidgets' &&
QT_QPA_PLATFORM=offscreen python -B -W error -m unittest discover -v
```

## Версия приложения

StorageCleaner использует Semantic Versioning. Подготовка первого публичного релиза описана в [CHANGELOG.md](CHANGELOG.md).

Команда `python -B -m app_version` выводит версию без загрузки интерфейса.
Сборка автономного приложения и DMG для Apple Silicon описана в [инструкции для macOS](docs/MACOS_BUILD.md).

## Безопасность и ограничения

- Сканирование работает в режиме только для чтения.
- Файлы не отправляются по сети.
- Символические ссылки пропускаются.
- Неоднозначные кодировки и неподдерживаемые ZIP исключаются из сравнения содержимого.
- Потенциальная экономия отражает логический объём, а не гарантированное освобождение места.
- Результаты анализа не являются рекомендацией к удалению файлов.
- Windows не поддерживается.

## Документация

- [Архитектура](docs/REFACTORING.md)
- [Миграция на Qt](docs/UI_MIGRATION.md)
- [Иконка приложения](docs/APP_ICON.md)
- [Нагрузочное тестирование](docs/QT_BENCHMARK.md)
- [Техническое ревью](docs/CODE_REVIEW.md)
- [GitHub Actions](docs/CI.md)
- [Финальные проверки](docs/FINAL_REVIEW.md)
- [Аудит распространения macOS](docs/DISTRIBUTION_COMPLIANCE.md)

## Лицензия

[MIT](LICENSE) · [Лицензии сторонних компонентов](docs/THIRD_PARTY_NOTICES.md)

Собственный код StorageCleaner распространяется по MIT. Пакет macOS
использует Qt, PySide6 и Shiboken на условиях LGPLv3. Уведомления и
тексты лицензий доступны в приложении через **Настройки → Лицензии**.
[Получение исходников библиотек](docs/LGPL_SOURCES.md) ·
[Замена библиотек](docs/LGPL_RELINKING.md)

Исходный код доступен в репозитории. Публичный релиз готового DMG пока не выполняется: необходимо подтвердить полноту соответствующих исходников и атрибуций сторонних библиотек, а для штатной установки — Developer ID и нотарификацию. Локальная и облачная сборки проверены, но это не подтверждение готовности к публичной поставке. [Статус готовности](docs/DISTRIBUTION_COMPLIANCE.md)
