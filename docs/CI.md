# Непрерывная интеграция

Workflow [CI](../.github/workflows/ci.yml) запускается при push и для pull
request. Для ручного запуска выберите **Actions → CI → Run workflow** и ветку.
Кнопка ручного запуска появится после добавления workflow в ветку по умолчанию.
[Событие workflow_dispatch](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#workflow_dispatch)

Каждое задание выполняется на стандартном GitHub-hosted runner `macos-15`
(arm64) с CPython 3.13 или 3.14. Лимит задания составляет 15 минут. Обе
версии выполняют проверки независимо, чтобы сбой одной оставлял результат
другой. Токену достаточно доступа `contents: read`, а checkout не сохраняет
его для последующих команд Git.
[Образ runner](https://github.com/actions/runner-images/blob/main/images/macos/macos-15-arm64-Readme.md)

Используются официальные `actions/checkout` v7.0.1 и `actions/setup-python`
v7.1.0, закреплённые по хешам коммитов. Ключ кеша pip учитывает
`requirements-qt.txt`. Задание каждый раз запускает установку зависимостей
из этого файла, используя кеш скачанных пакетов.
[Релиз checkout](https://github.com/actions/checkout/releases/tag/v7.0.1)
[Релиз setup-python](https://github.com/actions/setup-python/releases/tag/v7.1.0)

Для PySide6 Essentials и shiboken6 версии 6.12.1 опубликованы wheels
`cp310-abi3-macosx_14_0_universal2` с диапазоном Python `>=3.10,<3.16`.
Эти метаданные подходят обеим версиям матрицы на macOS 15 arm64.
Результат тестов в среде GitHub виден отдельно для каждого задания.
[PySide6 Essentials](https://pypi.org/project/PySide6-Essentials/6.12.1/#files)
[shiboken6](https://pypi.org/project/shiboken6/6.12.1/#files)

## Проверки

1. `git diff --check` проверяет пробельные ошибки во всём диапазоне push
   или в изменениях, которые PR вносит в свою целевую ветку. При первом push
   ветки используется общий предок с веткой по умолчанию. При ручном запуске
   проверяются изменения относительно первого родителя. Если общей истории
   или родителя нет, проверка выполняется относительно пустого дерева.
2. Все отслеживаемые файлы `*.py` компилируются в памяти выбранным Python.
   Файлы байткода эта проверка не создаёт.
3. pip устанавливает бинарные пакеты из `requirements-qt.txt`.
   Отдельный шаг импортирует shiboken6 и модули Qt, нужные тестам. Ошибка
   импорта останавливает задание до того, как unittest сможет пропустить
   Qt-модуль из-за отсутствия PySide6.
4. `python -B -W error -m unittest discover -v` запускает полный набор
   с `QT_QPA_PLATFORM=offscreen`. Ошибка или провал теста завершает задание
   с ошибкой. В текущем наборе 221 тест, из них 53 используют Qt.

## Проверка интерфейса

`offscreen` позволяет создавать Qt Widgets и проверять модели, навигацию,
сигналы и фоновые задачи без нативных окон. Отдельная проверка загрузки
библиотеки Cocoa на GitHub-hosted runner показала бы только доступность
плагина. Проверка нативных окон, системных диалогов, фокуса и оформления
зависит от состояния графической сессии, поэтому выполняется локально
на macOS. Следующая команда запускает тесты с Cocoa из корня проекта
в окружении с зависимостями Qt.
[Платформенные плагины Qt](https://doc.qt.io/qt-6/qguiapplication.html#platformName-prop)

```bash
QT_QPA_PLATFORM=cocoa python -B -W error -m unittest discover -v
```

Для воспроизведения CI используйте команду с `offscreen` из раздела
[«Тестирование» в README](../README.md#тестирование).

## Диагностика

Откройте **Actions → CI → нужный запуск**, затем задание для упавшей
версии Python и первый шаг с ошибкой.

| Шаг | Что проверить |
| --- | --- |
| **Set up Python** | Проверьте версию и архитектуру runner в начале лога. При ошибке кеша проверьте наличие `requirements-qt.txt` в проверяемой ревизии. |
| **Check Git whitespace** | Git указывает файл и строку. Локально используйте `git diff --check` для рабочих изменений и `git diff --cached --check` для подготовленных к коммиту. Для истории передайте те же две ревизии, что использует CI. Если Git сообщает об отсутствующей исходной ревизии, проверьте историю последнего push. |
| **Check Python syntax** | В сообщении Python указаны файл и строка. Воспроизведите ошибку на той же версии интерпретатора. |
| **Install Qt dependencies** | При `No matching distribution found` проверьте версии в `requirements-qt.txt`, версию Python, архитектуру и опубликованные wheels. |
| **Verify Qt test dependencies** | Проверьте, что pip и тесты используют один интерпретатор. Сравните версии `PySide6-Essentials` и `shiboken6` через `python -m pip show PySide6-Essentials shiboken6`. |
| **Run all unittests** | Найдите имя теста и traceback. Воспроизведите его через `QT_QPA_PLATFORM=offscreen python -B -W error -m unittest -v <идентификатор_теста>`, затем запустите полный набор. При ошибке загрузки платформы повторите запуск с `QT_DEBUG_PLUGINS=1`. При тайм-ауте проверьте последний шаг и последнюю строку тестового лога. |
