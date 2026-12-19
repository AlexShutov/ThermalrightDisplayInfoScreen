# memory/sessions/ — архивированные передачи сессий

Неизменяемые, датированные снимки исходящего содержимого `SESSION.md` (по одному на завершение сессии).
Это история, а не живое состояние. Читать по требованию, когда `SESSION.md` ссылается на прошлую сессию.

| Дата | Slug | Тема |
|------|------|------|
| 2026-11-04 | theme-manager-planning | Планирование: архитектура менеджера тем + Qt-адаптера, тех-стек, железо, система памяти |
| 2026-11-07 | panel-overlay-geometry | Диагностика «тема не показывается» (оверлей поверх темы), геометрия композит-колец (4 шт, поля 2мм, зазор 1мм, радиус 5→10мм) |
| 2026-11-07 | common-package-naming-gate | Пакет common (easing/focus/background + IndicatorBackgroundDrawer), рефактор индикаторов, читаемые имена, гейт проверки имён (check_names + pre-commit), шорткаты кп/ктп |
| 2026-12-18 | test-screen-handoff | Тестовый экран: снимок test_screen.yaml, лаунчер/verify tools/test_screen.py (эксклюзивность демона), handoff.md, fresh_install.sh, env композита в менеджере |
| 2026-12-19 | trcc-upstream-merge-overlay | Мерж апстрима trcc 9.12.9 в форк (overlay capability адаптирован к PanelDrawing/слоям/OverlayDriver, Pillow-фолбэк 4:4:4), баг-аудит и сверка с issues, схема фона background.path, живой тестовый экран 7 PASS |