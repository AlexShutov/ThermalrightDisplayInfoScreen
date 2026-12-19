# Промпт первоначальной установки на чистый MacBook

Файл-промпт для нового ИИ-агента на новом компьютере (скопировать блок ниже в чат новой сессии).
Репозиторий с этим файлом: `https://github.com/AlexShutov/ThermalrightDisplayInfoScreen.git`
(клонировать с сабмодулями: `git clone --recurse-submodules ...`).

## Что клонировать

- Основной проект — **`ThermalrightDisplayInfoScreen`** (дашборд: менеджер тем, тестовый экран, конфиги,
  `deploy/fresh_install.sh`, `handoff.md`, `theme_reviews/`, сабмодуль `DashboardWidgets`).
- `DashboardWidgets` — сабмодуль основного проекта, подтягивается при клонировании с `--recurse-submodules`;
  отдельно его клонировать не нужно и недостаточно.
- `trcc` — **не сабмодуль** дашборда; это отдельный форк
  `https://github.com/AlexShutov/thermalright-trcc-linux.git`, ветка `module-overlay-on-top-of-theme`.
  Его клонирует `deploy/fresh_install.sh` (или агент вручную по промпту). При простом клоне дашборда
  trcc сам не появится.

Нужно до запуска: macOS, интернет, `git`, Python 3.14+ с `venv` (например Homebrew), `ffmpeg`
(`brew install ffmpeg`), панель Thermalright Trofeo Vision 11.3 подключена по USB (`0416:5408`).

## Промпт (скопировать в чат)

```text
Установи и запусти проект с нуля на этом MacBook.

Репозиторий дашборда: https://github.com/AlexShutov/ThermalrightDisplayInfoScreen.git
(клонировать с сабмодулями: git clone --recurse-submodules). trcc-форк (ветка
module-overlay-on-top-of-theme) отдельным сабмодулем не является — его клонирует установочный скрипт.

Шаги:
1. Прочитай handoff.md и AGENTS.md в корне репозитория.
2. Запусти установку с нуля из корня репозитория: bash deploy/fresh_install.sh
   Скрипт сам склонирует дашборд с сабмодулем DashboardWidgets и trcc-форк в ветке
   module-overlay-on-top-of-theme в папку "fresh install", создаст .venv и .venv-trcc,
   установит зависимости и поднимет тестовый экран.
3. Проверь установленный экран из клона (папка по умолчанию "fresh install/hardwarescreen"):
   "fresh install/hardwarescreen/.venv/bin/python" "fresh install/hardwarescreen/tools/test_screen.py" verify
   Нужно 7 PASS, 0 FAIL. (Если ставил в другой каталог — .venv/bin/python tools/test_screen.py verify из клона.)
4. Убедись, что на панели Thermalright Trofeo Vision 11.3 (USB 0416:5408) показывается тема e054
   с прозрачным оверлеем дашборда: столбцы слева, кольца справа с круговой легендой, тестовые значения
   обновляются, окно конфигуратора темы открыто.
5. Если что-то не так — разберись по handoff.md (разделы «Проверка», «Грабли») и исправь.
```

## Если проект уже установлен

Фраза **«запусти тестовый экран»** в чате = `.venv/bin/python tools/test_screen.py up` из корня
репозитория (поднимает снимок из `test_screen.yaml` и проверяет `verify`); подробности — `handoff.md`.
