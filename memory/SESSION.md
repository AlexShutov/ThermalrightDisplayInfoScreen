# SESSION.md — живая передача (читать первой)

Состояние текущего прогона. Постоянные факты живут в индексе `MEMORY.md` + файлах-темах; этот файл
держит только «где мы и что дальше» для ЭТОГО прогона. Завершение: заархивировать этот файл в
`memory/sessions/YYYY-MM-DD-<slug>.md`, добавить строку в `README.md` этой папки, затем переписать его.

Исходящий `SESSION.md` этого прогона заархивирован в
`memory/sessions/2026-12-18-test-screen-handoff.md`.

## Где мы

Задача: **менеджер тем / SDK** поверх `trcc daemon` (локальный HTTP-сервис + модуль-адаптер, рисующий
дашборд прозрачным оверлеем поверх живой темы). Dev + runtime = **macOS** сегодня; Pi 5 / Orange Pi 6 Plus —
будущее.

Текущее состояние экрана, команды и грабли описаны в **`handoff.md`** (корень репозитория).
**Триггер в чате: «запусти тестовый экран» → `.venv/bin/python tools/test_screen.py up`.**
Проверка: `.venv/bin/python tools/test_screen.py verify`; остановка: `.venv/bin/python tools/test_screen.py down`.
Снимок экрана — `test_screen.yaml` (тема e054, яркость 100, mode day, композит `rings_right`, 6 тестовых
гейджей stubdata, конфигуратор темы).

## Сделано (этот прогон) — закоммичено и запушено

- **Менеджер передаёт env композита + STATE_FILE в дочерние trcc-вызовы** (`fb49621`):
  `src/manager/config.py` (`ThemeSettings.env`), `src/manager/theme_source.py`
  (`TrccThemeApplier`/`build_reconciler` собирают `os.environ + env снимка + абсолютный
  HARDWARESCREEN_STATE_FILE`), `manager.yaml` (`theme_settings.env` со снимком композита),
  тесты `tests/test_theme_source.py`. Так даже авто-старт демона из CLI менеджера получает наш
  композит/раскладку и тот же state file.
- **Тестовый экран одной командой** (`642154f`): `test_screen.yaml` (снимок) +
  `tools/test_screen.py` (up/verify/down) + `tools/verify_test_screen.py` (7 проверок без побочных
  эффектов). `up`: синхронизация модуля, эксклюзивность демона (наш с полным env первым; чужие/лишние
  останавливаются; проверка сокета/лога), включение модуля dashboard, менеджер + `POST /theme`, stubdata,
  `cloud-load e054`, синхронизация маркеров themes.db/review_state, конфигуратор, ожидание лога оверлея,
  затем verify. `verify`: ровно один `trcc daemon` + владелец сокета + env снимка + существующий
  `manager_state.json`; trcc.json (module_overlay/developer_mode/modules.dashboard); лог
  `dashboard: enabled` + `overlay.show` без последующего `overlay.end`; `trcc status --json`
  (key/overlay_enabled/brightness; background_path — из trcc.json, т.к. статус его не отдаёт);
  менеджер health/seq рост/непустые setup+values; пиксельная проверка оверлея в `BuildPreview` PNG
  (столбцы x<620 + кольца центр (1700,220), радиусы 60..212, ≥2 общих гейджа, допуск 12);
  процесс preview_app.py. `down` останавливает только наш стек.
- **Установка с нуля** (`2717b84`): `deploy/fresh_install.sh [каталог]` — клонирует дашборд с
  сабмодулями и trcc-форк на ветке `module-overlay-on-top-of-theme`, применяет JPEG 4:4:4 фикс
  `2243c5f` cherry-pick с детектом уже применённого патча (`--reverse --check`), создаёт `.venv` и
  `.venv-trcc` с editable-установками trcc/dashboard/DashboardWidgets, запускает `test_screen.py up`.
  `.gitignore`: добавлены `.runtime/` и `fresh install/`.
- **Документация и память** (docs-коммит этой передачи): `handoff.md` в корне, раздел «Тестовый экран»
  в `AGENTS.md`, архив исходящего `SESSION.md` → `memory/sessions/2026-12-18-test-screen-handoff.md`,
  строка в `memory/sessions/README.md`, ссылка в `memory/MEMORY.md`.

## Ворота (актуальны)

- `tools/quality_check.sh`: pytest зелёный (все тесты), ruff чисто в `src` и `tools`;
  mypy — только пре-существующие ошибки PySide6-стабов в `src/hardwarescreen/adapter/linear_dashboard.py`
  (11 шт., новых нет).
- `tools/check_names.py --all` → 0 нарушений; pre-commit hook проходит.
- Живое железо: `.venv/bin/python tools/test_screen.py up` → **7 PASS, 0 FAIL**; `verify` отдельно →
  7 PASS; проверены `down` → `up` и повторный `up` (переиспользование процессов).
- Процессы на момент передачи: daemon pid 67200, manager pid 67221, stubdata pid 67229, preview pid 67239;
  `manager_state.json`: seq≈56422, mode day, active_theme d037; themes.db current_theme=e054/100;
  `review_state.json` last=e054; установленный модуль совпадает с `dev/trcc-module-dashboard/dashboard`.
- Сабмодуль `DashboardWidgets` не трогался: `7055945`. Локальный trcc: ветка
  `module-overlay-on-top-of-theme`, HEAD `fe80e3c`; в форке тот же патч — ветка
  `jpeg-444-no-chroma-subsampling`, `2243c5f` (одинаковый patch-id).

## Открытые вопросы / следующий шаг

- Полный прогон `deploy/fresh_install.sh` на **чистом компьютере** ещё не выполнялся (на dev-машине он
  подменил бы текущий живой стек клоном); синтаксис и логика cherry-pick/идемпотентности проверены.
  Проверить на чистой машине: клон, venv, `test_screen.py up` с темой e054 из облака.
- При смене кода модуля (`dev/trcc-module-dashboard/dashboard/app.py`) или композита в `test_screen.yaml`
  просто выполнить `test_screen.py up` (демон перезапустится на наш же с полным env) или `down`/`up`.
- Грабли: быстрая ротация логов trcc (~20 мин на строки старта демона — `verify` упадёт по логу, `up`
  перезапустит наш демон для свежих строк); stubdata изредка сам переключает day/night (2% на тик).
