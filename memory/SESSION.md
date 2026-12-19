# SESSION.md — живая передача (читать первой)

Состояние текущего прогона. Постоянные факты живут в индексе `MEMORY.md` + файлах-темах; этот файл
держит только «где мы и что дальше» для ЭТОГО прогона. Завершение: заархивировать этот файл в
`memory/sessions/YYYY-MM-DD-<slug>.md`, добавить строку в `README.md` этой папки, затем переписать его.

Исходящий `SESSION.md` этого прогона заархивирован в
`memory/sessions/2026-12-19-trcc-upstream-merge-overlay.md`.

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

- **Мерж апстрима trcc 9.12.9 (`706fa7c`) в форк** `module-overlay-on-top-of-theme`, merge-коммит
  `6a350d65`, запушен в `fork`. Апстрим перестроил App на `PanelDrawing`/`ports`-пакет/слои; наша
  capability `overlay` адаптирована к новой архитектуре (`OverlayDriver` с собственным fps для статичной
  темы, слой `Inset` поверх метрик, `module_overlay` в схеме 8, capability в `MODULE_CAPABILITIES` и
  `doc/GUIDE_MODULES.md`), `BYTES_PER_PIXEL_RGB/RGBA` сохранены, JPEG 4:4:4 сохранён как TurboJPEG +
  Pillow-фолбэк (`_pillow_jpeg`, без libturbojpeg на macOS). `doc/REFERENCE_PORTS.md` перегенерирован;
  `PanelDrawing` не превышает god-class лимит (миксин `_OverlayDrawing`).
- **Дашборд под схему апстрима**: модуль дашборда запускает поток в `start()`/останавливает в `stop()`
  (`4a6168f`), берёт реальный размер панели и валидирует fps; менеджер и `tools/verify_test_screen.py`
  читают `background.path`/`background_file` с фолбэком на `background_path` (`2bee48b`); `fresh_install.sh`
  пропускает cherry-pick старого JPEG-коммита, если в ветке есть `_pillow_jpeg`.
- **Живой экран**: `down` старого стека свежей установки → `up` из основного репозитория → **7 PASS, 0 FAIL**
  при `verify` (тема e054 + прозрачный оверлей, столбцы+кольца видны в BuildPreview PNG).
- **Баг-аудит и сверка с issues апстрима**: промежуточный отчёт — `/tmp/trcc_upstream_audit.md`.
  Закрытые апстримом: #251 (потолок кадра/JPEG), #276, #291, #310, #334, #337; наши PR #335/#336 закрыты
  как заменённые (`ebc83f38` box/полный кадр, `fc622748` TurboJPEG), их поведение перенесено в форк.

## Ворота (актуальны)

- trcc тесты (`QT_QPA_PLATFORM=offscreen`, `-p no:asyncio`, `--timeout=45`): до мержа на форке —
  10551 passed / 58 failed / 53 errors / 137 skipped; после мержа и фиксов — 11068 passed / 54 failed /
  53 errors / 141 skipped; падения — платформенные/флаки вне изменённой области (наши overlay/JPEG/docs/god
  тесты зелёные).
- Дашборд: `bash tools/quality_check.sh` — pytest **178 passed**, ruff чисто, mypy — только 11 прежних
  ошибок PySide6-стабов в `linear_dashboard.py`; `tools/check_names.py --all` → 0; сабмодуль
  `DashboardWidgets` pytest зелёный; `tools/test_screen.py verify` → **7 PASS**.
- Живое железо: daemon pid 40131, manager 41664, stubdata 40170, preview 41710; `manager_state.json` seq≈57012.

## Открытые вопросы / следующий шаг

- Найденные и не закрытые апстримом баги нашего overlay-пути (см. `/tmp/trcc_upstream_audit.md`):
  отсутствие восстановления оверлея после рестарта для модулей без собственного цикла показа; на ошибке
  источника (`OSError`) оверлей закрывается без сброса выбора/уведомления модуля; оверлей не рисуется в
  `build_screencast_frame`/game-кадрах; у модуля дашборда панель размера берётся при первом attach (теперь
  пересоздаётся при смене панели/размера в `_sync_pipeline`).
- Полный прогон `deploy/fresh_install.sh` на чистом компьютере всё ещё не выполнялся (на dev-машине он
  подменил бы живой стек); скрипт обновлён под смерженную ветку и синтаксис проверен.
- Напоминание: не коммитить чужой untracked `tools/model_token_cost.py`.
