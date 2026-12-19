# trcc_module_api.md — API расширения (модуля) trcc

- Модуль = подкласс `BaseModule` с `key=`; переопределить `_enable`/`_disable`; опционально `start`/`stop`.
- Папка модуля: `module.json`, `__init__.py`, `app.py`, опционально `core/`, `ui/<face>/`.
- `module.json`: `key`, `min_trcc`, `default_on`; объявить `capabilities`, чтобы использовать
  panels/background и пр.
- CLI: `trcc system modules {list|on|off|developer|install-folder}`.
- Установка: `trcc system modules developer on` -> `install-folder <path> --yes` (unsigned, off) ->
  `on <key>`; сохраняется между рестартами демона.

## Кадр / фон
- `FrameSource.latest() -> RawFrame`, `close()`.
- Показ: `host.background.show(key, source, fps)`; возврат: `background.end(key)`.
- `BackgroundKind`: регистрировать через `host.themes.add_kind`; `play/resume/snapshot`;
  префикс = папка.
- Наблюдать входящие кадры: `host.frames.watch(handler)` -> `PanelPicture`.
- Доступ: `host.panels`, `host.settings`, `host.files.data_root()`.

## Гейт по capability (проверено)
Модуль обязан объявить нужные capabilities в `module.json`, иначе, напр.,
`Stub asked for 'panels' without declaring it in its module.json`.

## Наш модуль-заглушка (референс)
`dev/trcc-module-stub/stub/` — ключ `stub`, min_trcc `9.12.0`, `default_on false`, установлен + ON,
вызывается (проверено) (`HARDWARESCREEN_STUB: enabled host=ModuleScope`). Только GPL-3.0
(импортирует внутренности trcc).

## После мержа апстрима 9.12.9 (ветка форка `module-overlay-on-top-of-theme`, merge `6a350d65`)
- Апстрим перестроил App в коллабораторы: `ports/` стал пакетом (`core/ports/modules.py`, `render.py`),
  реализация — `services/panel_drawing.py` (`DrawingServices`), слои — `services/layers.py` (`Inset`),
  модули запускаются в сессии через `start(host)`/`stop(host)` (не в `_enable`!).
- Наша capability `overlay` адаптирована: `host.overlay` (`OverlayPort`) → `DrawingServices.show_overlay/
  end_overlay/overlay_source/panel_overlay` → `_OverlayDrawing`-миксин `PanelDrawing`; слой `Inset` рисуется
  поверх метрик (под Dynamic Island); `OverlayDriver` в `source_driver.py` тикает с fps модуля; сохранённый
  выбор — `DeviceSettings.module_overlay` (схема 8); capability объявлена в `MODULE_CAPABILITIES` и таблице
  `doc/GUIDE_MODULES.md`.
- Кадры: `RawFrame.has_alpha` (RGBA через `from_raw_rgba`), константы `BYTES_PER_PIXEL_RGB/RGBA`;
  JPEG 4:4:4 — TurboJPEG где есть, Pillow-фолбэк с `subsampling=0` где нет (`_pillow_jpeg`, macOS),
  Qt только если нет обоих; 4:2:0 — крайняя попытка после q=30.
- Схема 8: фон в `DeviceSettings.background` (`{"kind","path"}`), статус отдаёт `background_file`;
  менеджер и `tools/` читают и новую, и старую `background_path`.