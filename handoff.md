# Тестовый экран — текущее состояние и передача

Документ описывает «тестовый экран»: что сейчас должно быть на панели, как его поднять одной командой,
как проверить, что показывает именно он, а не случайный `trcc`, и что осталось на момент передачи.

## Что такое «тестовый экран» сейчас

Это собранный стек из четырёх процессов, который показывает на Thermalright Trofeo Vision 11.3
(`0416:5408`) тему **e054** из облачного каталога trcc, а **поверх неё** — прозрачный оверлей-композит
дашборда:

- **видео-тема `e054`** играет фоном (120 кадров, 15 fps), нативная яркость панели `100`;
- **линейный индикатор слева** (область 1472 px): вертикальные столбцы по гейджам, раскладка
  `explicit_gap`, столбец 10 мм, зазор 3 мм, паддинг 5 мм, выравнивание влево, скругления бара/заливки
  `0.3`, заливка снизу вверх, цвет заливки по значению (`value_color`);
- **кольца датчиков справа** (4 кольца: CPU, RAM, DISK, GPU) с **круговой легендой** (значение + подпись);
- **тестовые значения `stubdata`**: 6 гейджей (`cpu`, `ram`, `disk`, `gpu`, `fps`, `temp`), обновление
  каждые ~5 с; изредка (вероятность 2% на тик) продюсер сам переключает режим day/night;
- **палитра из `manager.yaml`**: снимок задаёт `mode: day` (менеджер пересчитывает активную палитру
  `background/panel/accent/text/muted` и кладёт её в `manager_state.json`);
- **открытое окно конфигуратора темы** `theme_reviews/preview_app.py` (PySide6): листание облачных тем +
  ползунок яркости (яркость запекается в видео темы, оверлей не затемняется).

Снимок экрана живёт в **`test_screen.yaml`** (YAML-первичный): устройство, тема, яркость, режим,
пути конфигов/маркеров/trcc/venv, лог-каталог лаунчера и `composite_env` (все `HARDWARESCREEN_*` композита).

## Триггер в новой сессии

Фраза **«запусти тестовый экран»** означает: выполнить из корня репозитория

```bash
.venv/bin/python tools/test_screen.py up
```

`up` поднимает ровно снимок `test_screen.yaml` и в конце печатает отчёт `verify`:

1. синхронизирует `app.py`, `module.json` (и `__init__.py`) модуля дашборда из `module.source_dir` в
   `module.install_dir` (атомарная замена через staging + `os.replace`);
2. **сначала** обеспечивает эксклюзивность демона: находит процессы `trcc daemon` и владельца сокета;
   наш демон с полным env снимка переиспользует, лишние/чужие останавливает, при отсутствии запускает
   наш `.venv-trcc/bin/python -m trcc daemon` отсоединённо (`start_new_session=True`, лог
   `.runtime/test_screen/daemon.log`) и ждёт, пока сокет перейдёт нашему PID;
3. идемпотентно включает модуль `dashboard` в trcc: `developer_mode`, запись установки
   (`install-folder <source_dir> --yes`, если записи нет), `modules on dashboard` — через CLI, но уже
   когда наш демон держит сокет (CLI не может авто-стартовать чужой демон);
4. поднимает/перезапускает менеджер `.venv/bin/hardwarescreen-manager --config manager.yaml` с env снимка,
   ждёт `health ok` и применяет `manager.mode` через `POST /theme`;
5. поднимает `stubdata` при отсутствии живого процесса и ждёт рост `seq` моста;
6. применяет тему снимка `.venv-trcc/bin/trcc theme cloud-load 0416:5408 e054` с env снимка (идемпотентно;
   на чистой машине скачивает тему из облака) и проверяет, что путь фона в `trcc.json` (`background.path`
   схемы 8 или старый `background_path`) оканчивается на `e054.mp4`;
7. синхронизирует маркеры текущей темы со снимком, если они существуют:
   `theme_reviews/themes.db` → `current_theme (id=1): tid=e054, brightness=100, video_path=NULL`,
   `theme_reviews/review_state.json` → `{"last": "e054"}` (чтобы конфигуратор открылся на теме снимка);
8. запускает конфигуратор `theme_reviews/preview_app.py`, если `preview.enabled` и скрипт есть (или
   переиспользует уже запущенный);
9. ждёт в свежем логе демона подтверждение оверлея (`dashboard: enabled (state_file=...)` и
   `overlay.show`/`show_overlay` без последующего `overlay.end`) и выполняет `verify`.

**Ожидаемый результат на панели:** фоном играет видео темы `e054`, слева видны цветные столбцы шести
тестовых гейджей, справа — четыре кольца с круговой легендой; на окне конфигуратора открыта тема `e054`.

Другие действия:

```bash
.venv/bin/python tools/test_screen.py verify   # проверка без побочных эффектов
.venv/bin/python tools/test_screen.py down     # аккуратно остановить наш стек
```

## Проверка (`verify`)

`verify` ничего не запускает и не меняет; каждая проверка печатает `PASS`/`FAIL` с диагностикой, итог —
`ИТОГ: N PASS, M FAIL`, код возврата ненулевой при любом `FAIL`.

1. **Демон эксклюзивен.** В системе ровно один процесс `trcc daemon`; PID владельца сокета
   `~/.cache/trcc.sock` равен этому PID; env процесса содержит все `HARDWARESCREEN_*` из снимка (включая
   `HARDWARESCREEN_COMPOSITE=rings_right`, раскладку/размеры) и `HARDWARESCREEN_STATE_FILE`, указывающий на
   существующий `manager_state.json`. FAIL сообщает «чужой/лишний демон» или конкретные расхождения env.
2. **Конфиг trcc.** `trcc.json`: `devices["0416:5408"].module_overlay == "dashboard"`,
   `app.modules.dashboard == true`, `app.developer_mode == true`.
3. **Лог демона.** В актуальных файлах из `trcc.logs_dir` после старта текущего демона есть строка
   `dashboard: enabled (state_file=` и `overlay.show: dashboard on <key>` (или `show_overlay: <key>`), и
   после последнего `overlay.show` нет `overlay.end` для этого ключа.
   *Грабли:* логи trcc быстро ротируются под DEBUG; события старта живут в `trcc.latest.log`/`.1` около
   ~20 минут. Если они вымылись, `verify` честно упадёт, а `up` перезапустит **наш же** демон с тем же env,
   чтобы получить свежее подтверждение.
4. **Статус панели.** `trcc status --json`: `lcd_devices[0].key == "0416:5408"`, `overlay_enabled == true`,
   `brightness == 100`, путь фона оканчивается на `e054.mp4`.
   Нюанс trcc 9.12.9: статус отдаёт `background_file`, а конфиг — `background.path` (`{"kind","path"}`);
   проверка берёт `background_file` из статуса, затем `background.path` из `trcc.json`, а старый
   `background_path` тоже читается на случай отката.
5. **Менеджер и мост.** `GET /health` → `status == "ok"`, `seq > 0`; за ~8 с `seq` растёт; в
   `manager_state.json` непустые `setup` (список) и `values` (словарь).
6. **В кадре реально виден оверлей.** `trcc dispatch BuildPreview key=0416:5408 encode=png --json` → PNG;
   из `manager_state.json` считаются ожидаемые цвета гейджей `value_color(доля)`; в зоне столбцов
   (`x < 620`) и в зоне колец (центр `(1700, 220)`, радиусы `60..212`) ищутся пиксели, близкие к этим
   цветам (допуск 12, минимум 30 пикселей на гейдж), до 4 попыток при смене `seq`. PASS только если
   совпало ≥2 отдельных гейджа в зоне колец **и** ≥2 в зоне столбцов, причём ≥2 общих для обеих зон.
   Случайная тема trcc без оверлея такой набор совпадений не даёт.
7. **Конфигуратор.** При `preview.enabled` процесс `theme_reviews/preview_app.py` жив.

Если на панели картинка без дашборда или чужой логотип — смотрите `FAIL` выше: чаще всего на сокете не наш
демон (п. 1), модуль выключен/оверлей закрыт (п. 2–3) или нет живых данных моста (п. 5); при пустом
`setup`/`values` модуль намеренно показывает чистую тему (`background.end(key)`).

## Текущее состояние на момент передачи (2026-12-19)

Проверено на живом железе после мержа апстрима trcc 9.12.9 (`706fa7c` → merge `6a350d65` на ветке форка
`module-overlay-on-top-of-theme`): `.venv/bin/python tools/test_screen.py up` и `verify` → **7 PASS, 0 FAIL**.

Процессы (pid — на момент передачи; после `down`/`up` меняются):

| Процесс | Команда | Env |
|---|---|---|
| наш `trcc daemon` | `.venv-trcc/bin/python -m trcc daemon` (pid 40131) | `composite_env` из снимка + `HARDWARESCREEN_STATE_FILE=/Users/shutov.aleksey9/AiTestProjects/hardwarescreen/manager_state.json` |
| менеджер | `.venv/bin/hardwarescreen-manager --config <repo>/manager.yaml` (pid 41664) | env снимка (композит + STATE_FILE), плюс `theme_settings.env` в `manager.yaml` |
| stubdata | `.venv/bin/hardwarescreen-stubdata --config <repo>/stubdata.yaml` (pid 40170) | env снимка |
| конфигуратор | `.venv-trcc/bin/python theme_reviews/preview_app.py` (pid 41710) | env снимка |

- Сокет `~/.cache/trcc.sock` принадлежит нашему демону; лог демона подтверждает `dashboard: enabled
  (state_file=.../manager_state.json)` и `overlay.show: dashboard on 0416:5408` без последующего `overlay.end`.
- `manager_state.json`: `seq ≈ 57012` на момент передачи (растёт каждые ~5 с от stubdata), `mode: "day"`,
  `active_theme: "d037"` (тема менеджера для режима day из `manager.yaml`), `setup` — 6 гейджей, `values` —
  6 значений.
- `theme_reviews/themes.db`: `current_theme` = `(id=1, tid="e054", brightness=100, video_path=NULL)`;
  `theme_reviews/review_state.json` = `{"last": "e054"}`.
- `trcc.json` (схема 8): `app.developer_mode=true`, `app.modules.dashboard=true`,
  `devices["0416:5408"].module_overlay="dashboard"`, `devices["0416:5408"].background` =
  `{"kind": "video", "path": "~/Library/Application Support/trcc/data/web/1920440/e054.mp4"}`.
- Установленный модуль в `~/Library/Application Support/trcc-user/modules/dashboard/` совпадает с исходниками
  `dev/trcc-module-dashboard/dashboard/`: `app.py` (44656 байт, sha256 начинается `b972bcf0d46f2afe`),
  `module.json` (264 байта, sha256 `d99dee2e0293a941`), `__init__.py`.
- Git:
  - main-репозиторий: коммиты этой передачи — `4a6168f` (модуль дашборда: сессионный lifecycle trcc,
    реальный размер панели, валидация fps), `2bee48b` (новая схема фона trcc 9.12.9 в менеджере и проверках),
    фикс `fresh_install.sh` и документация/память — последними коммитами; всё запушено в `origin/main`.
  - сабмодуль `DashboardWidgets`: `7055945` (не трогался).
  - локальный `trcc` (`/Users/shutov.aleksey9/AiTestProjects/trcc-thermalright`): ветка
    `module-overlay-on-top-of-theme`, HEAD `6a350d65` — мерж апстрима `706fa7c` (9.12.9); наш оверлей
    адаптирован к новым `PanelDrawing`/`ports`/слоям (`OverlayDriver` держит свой fps), RGBA и 4:4:4 JPEG
    сохранены (TurboJPEG + Pillow-фолбэк без libturbojpeg); ветка запушена в форк. Старый коммит JPEG-фикса
    `2243c5f` остаётся на ветке `jpeg-444-no-chroma-subsampling`.
- Логи лаунчера: `.runtime/test_screen/{daemon,manager,stubdata,preview}.log` (в `.gitignore`).
- Память: исходящий `SESSION.md` заархивирован в
  `memory/sessions/2026-12-19-trcc-upstream-merge-overlay.md`, строка добавлена в `memory/sessions/README.md`.

## Как поменять снимок в будущем

1. Отредактировать `test_screen.yaml` (тема/яркость/режим/`composite_env`/пути).
2. Если меняется композит или палитра — синхронно поправить `manager.yaml` (`theme_settings.env`,
   палитры/темы) и при необходимости `stubdata.yaml`.
3. Перезапустить: `.venv/bin/python tools/test_screen.py up` (при уже работающем стеке лаунчер
   переиспользует совпадающие процессы и перезапускает менеджер/stubdata, если их конфиг новее процесса;
   если менялся код модуля — перезапускает наш демон). Для гарантированно чистого старта и обновления
   окна конфигуратора — сначала `down`, затем `up`.
4. Проверить: `.venv/bin/python tools/test_screen.py verify` → все PASS.

## Установка с нуля на чистый компьютер

```bash
deploy/fresh_install.sh [целевая папка]
# по умолчанию целевая папка — "fresh install" в корне репозитория (путь с пробелом, везде кавычится)
```

Что делает (идемпотентно; понятно падает с диагностикой):

- клонирует `https://github.com/AlexShutov/ThermalrightDisplayInfoScreen.git` с сабмодулями
  (`--recurse-submodules`) в `<target>/hardwarescreen`;
- клонирует `https://github.com/AlexShutov/thermalright-trcc-linux.git` в `<target>/trcc`, переходит на
  ветку `module-overlay-on-top-of-theme` (после мержа апстрима 9.12.9 в ней уже есть JPEG 4:4:4: TurboJPEG и
  Pillow-фолбэк `_pillow_jpeg` в `qt.py`); cherry-pick старого коммита `2243c5fa...` выполняется только если
  в ветке нет `_pillow_jpeg` (клон старой ветки), с той же идемпотентной проверкой;
- создаёт `.venv` в клоне дашборда и ставит туда `pip install -e .`;
- создаёт `.venv-trcc` в клоне дашборда и ставит туда editable-пакеты: `<trcc_clone>`, клон дашборда и
  клон `DashboardWidgets` (daemon импортирует модуль дашборда из `.venv-trcc`);
- запускает из клона дашборда `.venv/bin/python tools/test_screen.py up` — синхронизирует модуль в
  `trcc-user/modules/dashboard` и поднимает экран с темой `e054` через `cloud-load`.

Нужно: интернет, git, Python 3.14+ с модулем `venv`, ffmpeg (скрипт проверяет всё это и падает с понятным
сообщением). Повторный запуск переиспользует клон/окружения (маркеры `.venv/.fresh_installed`,
`.venv-trcc/.fresh_installed`).

Готовый промпт для нового ИИ-агента на чистом компьютере — **`install_prompt.md`** в корне репозитория
(его же клонирует свежая установка): склонировать `ThermalrightDisplayInfoScreen` с сабмодулями →
`bash deploy/fresh_install.sh` → проверить `verify` (7 PASS).

## Грабли и как их обходит лаунчер

- **Гонка демонов.** Менеджер (сверка темы), конфигуратор (листание тем/яркость) и наш лаунчер вызывают
  `trcc` CLI. Если сокет свободен, CLI **сам стартует daemon без наших env** и занимает сокет раньше нас —
  тогда оверлей рисуется без композита/раскладки или с чужим `STATE_FILE`. Лаунчер гарантирует порядок:
  демон первым (с полным env снимка + абсолютным `HARDWARESCREEN_STATE_FILE`), дождаться сокета, и только
  потом модуль/менеджер/stubdata/тема/конфигуратор; все дочерние процессы получают env снимка через
  `child_environment`; менеджер дополнительно передаёт `theme_settings.env` + `HARDWARESCREEN_STATE_FILE`
  в свои дочерние trcc-вызовы (`src/manager/theme_source.py`). Чужие/лишние демоны лаунчер останавливает
  и ждёт освобождения сокета; вручную разбирать «погасил чужой демон» не нужно.
- **Модуль показывает оверлей только при живых данных.** `AdapterDriver` вызывает `show(key, source, fps)`
  только если панель attached **и** в состоянии непустые `setup`/`values`; иначе `background.end(key)` —
  чистая тема. На чистой машине `manager_state.json` появляется только после старта менеджера и первого
  тика/`setup` stubdata, поэтому `overlay.show` в логе возникает уже после запуска менеджера и stubdata.
- **Конфигуратор пишет текущую тему.** При листании тем окно пишет выбор в
  `theme_reviews/themes.db:current_theme` и `theme_reviews/review_state.json`. Снимок синхронизирует оба
  маркера на `e054`/яркость `100`, чтобы менеджер переприменял именно тему снимка, а конфигуратор открылся
  на `e054`. Если маркеров ещё нет на чистой машине, синхронизация их не создаёт (кроме случая, когда БД уже
  есть — тогда таблица `current_theme` создаётся по схеме `theme_reviews/theme_db.py`).
- **Быстрая ротация логов trcc.** Проверка лога опирается на последние файлы; после ~20 минут работы демона
  строки старта могут вымыться. Это не баг экрана: `up` перезапустит наш демон (только наш, с тем же env),
  чтобы вернуть свежие строки для `verify`.
- **`stubdata` изредка переключает day/night.** Вероятность 2% за тик (раз в 5 с) — экран может сам уйти в
  ночную палитру; `up` снова применяет `mode: day` из снимка. `verify` режим не проверяет (цвета заливок
  `value_color` от палитры не зависят).
- **`verify` без побочных эффектов.** Если на сокете нет нашего демона, проверки статуса и `BuildPreview`
  не вызывают `trcc` CLI (иначе он мог бы авто-стартовать демон), а сразу помечают FAIL с диагностикой.
- **`trcc status` и фон.** `trcc status --json` отдаёт `background_file`, конфиг — `background` (`kind`/`path`);
  проверка читает оба и поддерживает старый `background_path`.
