"""Phase 3: theme-manager dashboard adapter module (GPL-3.0, imports trcc).

Reads the manager's atomic bridge state file (``HARDWARESCREEN_STATE_FILE``),
publishes gauges to the panel as an OVERLAY ``FrameSource`` (on top of the
theme, which keeps playing beneath it), and defers ``overlay.show`` until a
panel is attached (the Phase 0 attach-race guard). The pure logic
(poller/layout/source/driver) lives in the MIT ``hardwarescreen`` package; this
module only wires it to ``host.overlay`` / ``host.panels``.
"""
# SPDX-License-Identifier: GPL-3.0-only
from __future__ import annotations

import logging
import math
import os
import threading
import time

from PIL import Image
from trcc.adapters.modules._base import BaseModule
from trcc.core.models import RawFrame
from trcc.core.ports import FrameSource

from hardwarescreen.adapter.dashboard import _palette
from hardwarescreen.adapter.driver import AdapterDriver
from hardwarescreen.adapter.poller import BridgePoller
from hardwarescreen.adapter.source import DashboardSource
from hardwarescreen.adapter.ui_density import resolve_density
from manager.store import AtomicStateFile

log = logging.getLogger("hardwarescreen.dashboard")


# Вспомогательные функции чтения env-настроек композита.


_KEY = "dashboard"

# Физическая диагональ панели Trofeo Vision (маркетинговый «11.3") в дюймах — для
# пересчёта «мм → px» через px_per_mm (когда размеры задаются в мм).
DEVICE_DIAGONAL_INCHES = 11.3
MM_PER_INCH = 25.4


def _optional_float_env(name: str) -> float | None:
    """Float из env (``HARDWARESCREEN_*``) либо ``None``, если пусто/не число."""
    raw = os.environ.get(name)
    if not raw:
        return None
    try:
        return float(raw)
    except ValueError:
        log.warning("dashboard: env %s=%r is not a float; ignored", name, raw)
        return None


def _optional_int_env(name: str) -> int | None:
    """Int из env (``HARDWARESCREEN_*``) либо ``None``, если пусто/не число."""
    raw = os.environ.get(name)
    if not raw:
        return None
    try:
        return int(raw)
    except ValueError:
        log.warning("dashboard: env %s=%r is not an int; ignored", name, raw)
        return None


def _rings_max_gauges(default: int) -> int:
    """Сколько первых датчиков показывать кольцами (``HARDWARESCREEN_RINGS_MAX_GAUGES``).

    Пустое/не число/`<= 0` → ``default`` (иначе работали бы все кольца без лимита).
    """
    value = _optional_int_env("HARDWARESCREEN_RINGS_MAX_GAUGES")
    return default if value is None or value <= 0 else value


def _ring_corner_fraction(
    env_name: str, mirror_fraction: float | None, default: float
) -> float:
    """Доля скругления конца сектора колец с той же пропорцией, что у линейного.

    Приоритет: явное ``HARDWARESCREEN_RING_*_CORNER_FRACTION`` → та же доля, что
    у линейного (``mirror_fraction``) → ``default``.  Зажимается в [0, 0.5] — доля
    толщины кольца (как у линейного — доля толщины столбца).
    """
    override = _optional_float_env(env_name)
    if override is not None:
        return min(max(0.0, override), 0.5)
    if mirror_fraction is not None:
        return min(max(0.0, mirror_fraction), 0.5)
    return default


def _color_palette_enabled() -> bool:
    """Включена ли цветовая палитра столбцов (градиент «значение → цвет»).

    ``HARDWARESCREEN_VALUE_COLOR`` = ``1``/``true``/``on`` → включено (по
    умолчанию); ``0``/``false``/``off`` → выключено (столбцы общим акцентом).
    """
    raw = os.environ.get("HARDWARESCREEN_VALUE_COLOR") or ""
    if raw.strip() == "":
        return True
    return raw.strip().lower() not in ("0", "false", "off", "no", "disable", "disabled")


def _env_flag(name: str, default: bool = True) -> bool:
    """Парсит булев env-флаг: ``1``/``true``/``on`` (или ``default``) — включено."""
    raw = (os.environ.get(name) or "").strip().lower()
    if raw == "":
        return default
    return raw not in ("0", "false", "off", "no", "disable", "disabled")


def _resolve_px_per_mm(size: tuple[int, int], env_value: float | None) -> float:
    """Сколько пикселей панели приходится на 1 мм.

    Если задан ``HARDWARESCREEN_PX_PER_MM`` — используется он; иначе выводим из
    физической диагонали (11.3") и пиксельного размера панели (квадратные пиксели):
    ``px_per_mm = diagonal_px / diagonal_mm``.
    """
    if env_value is not None and env_value > 0:
        return env_value
    width = max(1, int(size[0]))
    height = max(1, int(size[1]))
    diagonal_px = (width * width + height * height) ** 0.5
    diagonal_mm = DEVICE_DIAGONAL_INCHES * MM_PER_INCH
    return diagonal_px / diagonal_mm


# --- Константы композита «линейный индикатор слева + кольца датчиков справа» ---
# Стандартное число датчиков, показываемых КОЛЬЦАМИ: «первые 4» (чаще всего это
# конфигурируемые датчики, а весь ряд линейного слева — все сенсоры).  Переопределяется
# через ``HARDWARESCREEN_RINGS_MAX_GAUGES``.
COMPOSITE_RINGS_MAX_GAUGES = 4
# Отступ (маржа) от краёв панели до ЗОНЫ КОЛЕЦ, мм. Зона колец занимает почти весь
# экран (полную высоту панели), а отступ до края задаёт рендерер колец (edge_margin).
COMPOSITE_RINGS_MARGIN_MM = 2.0
# Зазор между краями соседних колец, мм.
RING_GAP_MM = 1.0
# Радиус внутренней границы самого внутреннего кольца, мм (маленький центр →
# кольца толстые, почти на весь круг).
RINGS_INNER_RADIUS_MM = 7.0
# Доля полу-стороны, до которой заполняются кольца: близко к 1, чтобы кольца были
# большими (вплоть до отступа ``COMPOSITE_RINGS_MARGIN_MM`` от краёв зоны).
COMPOSITE_RINGS_OUTER_FRACTION = 0.96
# Зазор между левым линейным регионом и правой зоной колец, px.
COMPOSITE_INNER_GAP_PX = 8

# Время нарастания/затухания выделения колец в начале окна данных (выбор меняется
# вместе со сменой данных и держится весь показ ~5 с); то же, что у линейного.
RING_SELECTION_TRANSITION_S = 0.6


def _composite_enabled() -> bool:
    """Включён ли композит «линейный слева + кольца справа».

    ``HARDWARESCREEN_COMPOSITE`` = ``rings_right`` → композит; любой другой
    (в т.ч. пустой) → только линейный индикатор (прежнее поведение).
    """
    return (os.environ.get("HARDWARESCREEN_COMPOSITE") or "").strip().lower() == "rings_right"


def _composite_regions(size: tuple[int, int], px_per_mm: float) -> dict:
    """Регионы кадра для композита.

    Возвращает ``left_size`` (линейный индикатор), ``rings_size`` (квадратная зона
    колец — почти весь экран: полная высота панели) и ``rings_x``/``rings_y``
    (верхний левый угол зоны колец, у правого края панели). Отступ ``2мм`` от
    краёв до самих колец задаёт рендерер (см. ``COMPOSITE_RINGS_MARGIN_MM``).
    """
    panel_w, panel_h = int(size[0]), int(size[1])
    rings_side = panel_h
    rings_x = max(0, panel_w - rings_side)
    rings_y = 0
    left_width = max(1, rings_x - COMPOSITE_INNER_GAP_PX)
    return {
        "left_size": (left_width, panel_h),
        "rings_size": (rings_side, rings_side),
        "rings_x": rings_x,
        "rings_y": rings_y,
    }


# --- Легенда колец (надписи датчиков вокруг кольцевой группы) ---
# Легенда доступна ТОЛЬКО в композите «линейный слева + кольца справа» — это её
# владелец.  Сторона определяется автоматически по положению колец в панели либо
# переопределяется через ``HARDWARESCREEN_RINGS_LEGEND_SIDE`` (``left/right/both``).
# Цвет текста — как у подписей линейного (белый); подложка — цвет датчика с
# непрозрачностью ~0.9 (значения берутся из сабмодуля `activityrings.rings_legend`).
RING_LEGEND_TEXT_COLOR = (255, 255, 255)


def _ring_legend_enabled() -> bool:
    """Включена ли легенда колец (``HARDWARESCREEN_RINGS_LEGEND``, по умолчанию ``1``)."""
    return _env_flag("HARDWARESCREEN_RINGS_LEGEND", True)


def _ring_legend_side(size: tuple[int, int], region: dict, override: str | None):
    """Определяет сторону легенды: LEFT/RIGHT/BOTH по положению колец в панели.

    Если задан ``override`` (``HARDWARESCREEN_RINGS_LEGEND_SIDE``) — используем его
    (см. ``parse_legend_placement``).  Иначе: кольца прижаты к ПРАВОМУ краю → свободна
    левая сторона (``LEFT``); к ЛЕВОМУ краю → ``RIGHT``; когда места хватает и там, и
    там (кольца по центру) → ``BOTH``.
    """
    from activityrings.rings_legend import LegendPlacement, parse_legend_placement  # noqa: PLC0415

    parsed = parse_legend_placement(override)
    if parsed is not None:
        return parsed
    panel_w = int(size[0])
    rings_x = int(region["rings_x"])
    rings_side = int(region["rings_size"][0])
    left_space = rings_x
    right_space = max(0, panel_w - (rings_x + rings_side))
    if right_space <= 0 and left_space > 0:
        return LegendPlacement.LEFT
    if left_space <= 0 and right_space > 0:
        return LegendPlacement.RIGHT
    return LegendPlacement.BOTH


class _BridgeFrameSource(FrameSource):
    """Adapts our raw-RGB DashboardSource into a trcc ``RawFrame``."""

    name = "dashboard.source"

    def __init__(self, source: DashboardSource) -> None:
        self._src = source

    def latest(self) -> RawFrame:
        w, h = self._src.size
        return RawFrame(data=self._src.latest(), width=w, height=h)

    def close(self) -> None:
        self._src.close()


class CompositeDashboardRenderer:
    """Композитный ``frame_renderer``: линейный индикатор слева + кольца справа.

    Контракт ``DashboardSource.frame_renderer``: ``__call__(setup, values, palette,
    size, background) -> bytes`` (RGBA ``w*h*4`` — ПРОЗРАЧНЫЙ оверлей). Обёрнутый
    Qt-линeйный рендерер рисует ЛЕВЫЙ регион (RGBA-оверлей), а
    ``activityrings.render_gauge_rings`` — зону колец справа (кольцо на каждый датчик);
    всё компонуется на прозрачном слое и возвращается единым RGBA-оверлеем. trcc
    кладёт его ПОВЕРХ живой темы панели, поэтому фон НЕ закрашиваем — сквозь
    прозрачные места видна тема (то же поведение, что у линейного пути).

    Кольца повторяют данные линейного: для каждого датчика ``min/max`` → доля,
    цвет — ``value_color`` (при цветовой палитре) или общий акцент палитры.
    """

    def __init__(
        self,
        linear,
        size: tuple[int, int],
        *,
        px_per_mm: float,
        value_palette_on: bool,
        ring_start_corner_fraction: float = 0.5,
        ring_end_corner_fraction: float = 0.0,
        ring_max_gauges: int | None = None,
        ring_legend: bool = True,
        ring_legend_side: str | None = None,
    ):
        self._linear = linear
        self._size = (int(size[0]), int(size[1]))
        regions = _composite_regions(self._size, px_per_mm)
        self._left_size = regions["left_size"]
        self._rings_size = regions["rings_size"]
        self._rings_x = regions["rings_x"]
        self._rings_y = regions["rings_y"]
        self._value_palette_on = value_palette_on
        self._px_per_mm = px_per_mm
        # Сколько первых датчиков показывать КОЛЬЦАМИ. В отличие от левого линейного
        # (там всегда все столбцы), кольца могут показывать только первые ``N`` датчиков.
        # ``None`` — все датчики.
        self._ring_max_gauges = ring_max_gauges
        # Скругление концов сектора колец: та же пропорция, что у линейного
        # (по умолчанию), с возможностью отдельно переопределить через env.
        self._ring_start_corner = ring_start_corner_fraction
        self._ring_end_corner = ring_end_corner_fraction
        # Легенда колец: выключить/включить и сторона (LEFT/RIGHT/BOTH) — определяется
        # по положению колец в панели либо через ``HARDWARESCREEN_RINGS_LEGEND_SIDE``.
        self._ring_legend_on = ring_legend
        self._ring_legend_side = _ring_legend_side(self._size, regions, ring_legend_side)
        # Общий драйвер выделения для колец И линейного (одинаковые случайные датчики
        # на обоих графиках).  Создаётся лениво при первом рендере (``common.selection``
        # импортируем позже — он headless, но живёт в сабмодуле).
        self._selection = None
        self._selection_signature: object | None = None

    def __call__(self, setup, values, palette, size, background=None) -> bytes:
        pal = _palette(palette or {})
        canvas = Image.new("RGBA", self._size, (0, 0, 0, 0))
        if (setup or []) and (values or {}):
            now = time.monotonic()
            # Левый ряд показывает ВСЕ сенсоры (из ``setup`` плюс те, что есть только в
            # ``values``); кольца справа — только первые ``N`` из них.  ВЫДЕЛЕНИЕ общее:
            # случайные датчики выбираются из набора КОЛЕЦ (первые ``N``), чтобы один и тот
            # же столбец можно было подсветить и на линейном, и на кольце.
            shared_gauges = self._left_gauges(setup, values)
            rings_gauges = self._rings_gauges(shared_gauges)
            ring_focus = self._compute_ring_focus(rings_gauges, values, now)
            linear_focus = self._pad_ring_focus(ring_focus, len(shared_gauges))
            raw_left = self._linear(
                shared_gauges, values, palette, self._left_size, None, focus=linear_focus
            )
            left_img = self._bytes_to_image(raw_left, self._left_size)
            if left_img is not None:
                canvas.alpha_composite(left_img, (0, 0))
            # Шрифт легенды колец берём из линейного: фактический кегль/жирность
            # подписей (после рендера линейного уже есть геометрия раскладки).
            legend_font = self._ring_legend_font(shared_gauges)
            rings_img = self._render_rings(
                rings_gauges, values, pal, ring_focus, canvas, legend_font
            )
            if rings_img is not None:
                canvas.alpha_composite(rings_img, (self._rings_x, self._rings_y))
        return canvas.tobytes()

    # Проброс настроек колонок линейного индикатора: композит адресует датчики по
    # уникальному ``id`` (или индексу), а переопределения применяет внутренний
    # ``self._linear``.  Это позволяет менять цвет/текст колонок вокруг, не трогая
    # способ компоновки колец.
    def set_column(self, target, *, color=None, text_color=None,
                   text=None, label=None) -> None:
        self._linear.set_column(target, color=color, text_color=text_color,
                                text=text, label=label)

    def set_color(self, target, color) -> None:
        self._linear.set_color(target, color)

    def set_text_color(self, target, color) -> None:
        self._linear.set_text_color(target, color)

    def set_text(self, target, text) -> None:
        self._linear.set_text(target, text)

    def set_label(self, target, label) -> None:
        self._linear.set_label(target, label)

    def clear_column(self, target) -> None:
        self._linear.clear_column(target)

    def clear_columns(self) -> None:
        self._linear.clear_columns()

    @staticmethod
    def _bytes_to_image(raw: bytes, size: tuple[int, int]) -> Image.Image | None:
        width, height = size
        if len(raw) >= width * height * 4:
            return Image.frombytes("RGBA", size, raw[: width * height * 4])
        if len(raw) == width * height * 3:
            return Image.frombytes("RGB", size, raw)
        return None

    @staticmethod
    def _ring_content_signature(setup, values):
        """Отпечаток данных колец — его смена открывает новое окно выделения."""
        return (
            tuple((g.get("id"), g.get("label"), g.get("min"), g.get("max"),
                   g.get("unit")) for g in (setup or [])),
            tuple(sorted((values or {}).items())),
        )

    def _left_gauges(self, setup, values):
        """Набор датчиков для ЛЕВОГО ряда (все столбцы).

        Берём датчики из ``setup`` (у них есть min/max/label/unit), плюс синтезируем
        столбец для каждого датчика, который есть только в ``values`` — так линейный
        ряд показывает ВСЕ сенсоры, даже если в настройках задано меньше (например,
        setup = 4 конфигурируемых, а сенсоры дают 6).
        """
        gauges = list(setup)
        known_ids = {gauge.get("id") for gauge in gauges}
        for sensor_id in sorted((values or {}).keys()):
            if sensor_id not in known_ids:
                known_ids.add(sensor_id)
                gauges.append(
                    {
                        "id": sensor_id,
                        "label": str(sensor_id).upper(),
                        "unit": "",
                        "min": 0.0,
                        "max": 100.0,
                    }
                )
        return gauges

    def _rings_gauges(self, shared_gauges):
        """Набор датчиков для колец: все, либо только первые ``N`` (``ring_max_gauges``)."""
        if self._ring_max_gauges is not None and self._ring_max_gauges > 0:
            return list(shared_gauges[: self._ring_max_gauges])
        return list(shared_gauges)

    def _compute_ring_focus(self, rings_gauges, values, now):
        """Общий фокус выделения (2 случайных датчика) для колец И линейного.

        Выбираем случайные датчики из набора КОЛЕЦ (первые ``N``) — так один и тот же
        столбец всегда можно подсветить и на линейном, и на кольце (одинаковое
        выделение на обоих графиках).  Новое окно открывается при смене состава
        датчиков или их значений.
        """
        from common.selection import SelectionController  # noqa: PLC0415

        count = len(rings_gauges)
        if count <= 0:
            return []
        if self._selection is None:
            self._selection = SelectionController(
                transition_s=RING_SELECTION_TRANSITION_S, select_count=2
            )
        sig = self._ring_content_signature(rings_gauges, values)
        if sig != self._selection_signature:
            self._selection_signature = sig
            self._selection.enabled = True
            self._selection.advance(now, count)
        return self._selection.focus(now, count)

    def _pad_ring_focus(self, ring_focus, total):
        """Дополняет фокус колец нулями до числа столбцов линейного (индексы совпадают)."""
        return list(ring_focus) + [0.0] * max(0, total - len(ring_focus))

    def _render_rings(
        self, setup, values, pal, focus, canvas=None, legend_font=None
    ) -> Image.Image | None:
        try:
            from activityrings.rings import gauge_ring_bases, render_gauge_rings
            from activityrings.rings_layout import SelectionRingsLayoutManager

            from hardwarescreen.adapter.dashboard import value_color
        except Exception as exc:  # noqa: BLE001 - кольца опциональны
            log.warning("dashboard: composite rings unavailable: %s", exc)
            return None
        entries: list[tuple[str, str, tuple[int, int, int], float]] = []
        value_texts: list[str] = []
        progress: dict[str, float] = {}
        for gauge in setup:
            gid = gauge.get("id", "")
            ring_key = str(gid)
            vmin = float(gauge.get("min", 0))
            vmax = float(gauge.get("max", 100))
            raw = values.get(gid)
            denominator = (vmax - vmin) if vmax > vmin else 0
            if isinstance(raw, (int, float)) and denominator:
                fraction = (raw - vmin) / denominator
            else:
                fraction = 0.0
            fraction = max(0.0, min(1.0, fraction))
            if isinstance(raw, (int, float)):
                value_text = f"{raw:.0f}{gauge.get('unit', '')}"
            else:
                value_text = "n/a"
            if self._value_palette_on:
                color = tuple(value_color(fraction))
            else:
                color = tuple(pal.get("accent") or (250, 250, 250))
            entries.append((ring_key, gauge.get("label", ""), color, 1.0))
            value_texts.append(value_text)
            progress[ring_key] = fraction
        if not entries:
            return None
        count = len(entries)
        # Фокус приходит из общего драйвера (см. ``_compute_ring_focus``); подгоняем
        # под число колец на случай рассинхрона.
        focus = list(focus[:count]) + [0.0] * max(0, count - len(focus))
        # Порядок колец «из центра наружу»: первый датчик линейного (слева) — центральное
        # (внутреннее) кольцо, последний — внешнее.  Раскладчик колец делает первым
        # внешнее кольцо, поэтому разворачиваем и порядок колец, и фокус.
        entries_for_rings = list(reversed(entries))
        value_texts_for_rings = list(reversed(value_texts))
        focus_for_rings = list(reversed(focus))
        margin_px = round(COMPOSITE_RINGS_MARGIN_MM * self._px_per_mm)
        gap_mm = _optional_float_env("HARDWARESCREEN_RINGS_GAP_MM")
        if gap_mm is None:
            gap_mm = RING_GAP_MM
        gap_px = round(gap_mm * self._px_per_mm)
        inner_radius_mm = _optional_float_env("HARDWARESCREEN_RINGS_INNER_RADIUS_MM")
        if inner_radius_mm is None:
            inner_radius_mm = RINGS_INNER_RADIUS_MM
        inner_radius_px = round(inner_radius_mm * self._px_per_mm)
        # Единый раскладчик колец: он же даёт ``outer_radius`` (внешний край самого
        # внешнего кольца), от которого отсчитываем радиус окружности легенды.
        manager = SelectionRingsLayoutManager(
            ring_bases=gauge_ring_bases(entries_for_rings),
            outer_fraction=COMPOSITE_RINGS_OUTER_FRACTION,
            edge_margin=float(margin_px),
            ring_gap_px=float(gap_px),
            inner_radius=float(inner_radius_px),
        )
        rings_side = int(self._rings_size[0])
        measured = manager.measure(rings_side, None, focus_for_rings)
        try:
            ring_img = render_gauge_rings(
                entries_for_rings,
                self._rings_size,
                progress=progress,
                focus=focus_for_rings,
                layout_manager=manager,
                track_color=tuple(pal.get("muted") or (0, 0, 0)),
                start_corner_fraction=self._ring_start_corner,
                end_corner_fraction=self._ring_end_corner,
                full_ring_glow=self._value_palette_on,
            )
        except Exception as exc:  # noqa: BLE001 - слишком много датчиков и т.п.
            log.warning("dashboard: cannot render gauge rings: %s", exc)
            return None
        if self._ring_legend_on and canvas is not None and legend_font is not None:
            self._draw_ring_legend(
                canvas, entries_for_rings, measured.outer_radius, legend_font,
                value_texts_for_rings,
            )
        return ring_img

    def _ring_legend_font(self, shared_gauges):
        """Шрифт легенды колец из линейного (кегль/жирность подписей) либо ``None``."""
        if not self._ring_legend_on:
            return None
        labels = [gauge.get("label", "") for gauge in shared_gauges]
        try:
            return self._linear.legend_font(labels)
        except Exception as exc:  # noqa: BLE001 - шрифт не критичен, без него просто нет подписей
            log.warning("dashboard: ring legend font unavailable: %s", exc)
            return None

    def _draw_ring_legend(
        self, canvas, entries_for_rings, outer_radius, legend_font, value_texts=None
    ) -> None:
        """Рисует круговую легенду колец на ``canvas`` (полный RGBA-оверлей).

        Подписи датчиков (по одной на кольцо, вида ``label: value``) размещаются на
        окружности радиусом ``outer_radius + 1 см`` вокруг центра колец; подложки —
        цвет датчика с непрозрачностью ~0.9, текст — тем же шрифтом и жирностью, что
        подписи линейного (``legend_font`` = ``(резолвленный шрифт, кегль, обводка,
        трекинг)``) и пристыкован к левому краю подложки; ширина подложки фиксируется
        по зарезервированной зоне значения (``value_texts``), чтобы не «прыгала».
        """
        from activityrings.rings_legend import (  # noqa: PLC0415
            RING_LEGEND_LABEL_PAD_MM,
            RING_LEGEND_RADIUS_CLEARANCE_MM,
            CircleLegendLayoutManager,
        )

        font, _font_size, stroke_px, spacing_px = legend_font
        rings_side = int(self._rings_size[0])
        center = (self._rings_x + rings_side / 2.0, self._rings_y + rings_side / 2.0)
        legend_radius = outer_radius + RING_LEGEND_RADIUS_CLEARANCE_MM * self._px_per_mm
        labels = [entry[1] for entry in entries_for_rings]
        colors = [tuple(entry[2]) for entry in entries_for_rings]
        manager = CircleLegendLayoutManager(
            center=center,
            radius=legend_radius,
            view_size=self._size,
            placement=self._ring_legend_side,
            font=font,
            text_color=RING_LEGEND_TEXT_COLOR,
            padding_px=RING_LEGEND_LABEL_PAD_MM * self._px_per_mm,
            letter_spacing_px=float(spacing_px),
            text_stroke_px=float(stroke_px),
        )
        manager.render(canvas, labels, colors, list(value_texts) if value_texts else None)


class DashboardModule(BaseModule, key=_KEY):
    """Bridge state -> dashboard gauges on the panel background."""

    title = "Dashboard"
    summary = "Theme-manager dashboard adapter"
    default_on = False

    def _enable(self, host) -> None:
        # Регистрация без потоков и железа: trcc вызывает _enable в каждом App
        # (включая одноразовые CLI-команды), а start() — только в сессии.
        self._host = host
        self._stop_event = None
        self._thread = None
        self._poller = None
        self._source = None
        self._frame_source = None
        self._driver = None
        self._panel_key = None
        self._panel_size = None
        self._background = None

    def start(self, host) -> None:
        """Запускает опрос моста состояния в текущей сессии trcc."""
        self._host = host
        render_fps = _optional_float_env("HARDWARESCREEN_RENDER_FPS")
        if render_fps is None or not math.isfinite(render_fps) or render_fps <= 0:
            render_fps = DEFAULT_RENDER_FPS
        state_file = os.environ.get("HARDWARESCREEN_STATE_FILE", "manager_state.json")
        self._poller = BridgePoller(AtomicStateFile(state_file))
        # Необязательный кадр темы под датчиками (фон оверлея). Задаётся env в
        # демоне trcc; если не задан — сплошной фон палитры.
        self._background = self._load_background(
            os.environ.get("HARDWARESCREEN_BACKGROUND_IMAGE")
        )
        stop_event = threading.Event()
        self._stop_event = stop_event
        self._thread = threading.Thread(
            target=self._loop,
            args=(stop_event, host, self._poller, render_fps, self._background),
            name="hardwarescreen-dashboard",
            daemon=True,
        )
        self._thread.start()
        log.info(
            "dashboard: enabled (state_file=%s, render_fps=%g)",
            state_file, render_fps,
        )

    def _loop(
        self,
        stop_event: threading.Event,
        host,
        poller: BridgePoller,
        render_fps: float,
        background: Image.Image | None,
    ) -> None:
        """Опрашивает мост и держит оверлей на актуальной панели, пока модуль запущен."""
        while not stop_event.is_set():
            try:
                # Держим последнее состояние на тихих тиках, чтобы изменившийся seq
                # не приняли за «нет данных» (иначе оверлей гасился бы каждый опрос).
                state = poller.poll() or poller.last
                # Оверлей принадлежит ПАНЕЛИ (устройству), а не модулю: overlay.show/end
                # принимают ключ панели, поэтому берём его из подключённых панелей.
                keys = host.panels.attached()
                panel_key = keys[0] if keys else None
                if panel_key is not None:
                    size = host.panels.size(panel_key)
                    if size is not None:
                        self._sync_pipeline(
                            host, panel_key, size, poller, render_fps, background
                        )
                driver = self._driver
                if driver is not None:
                    attached = panel_key is not None and panel_key == self._panel_key
                    driver.update(state, attached, self._panel_key)
            except Exception as exc:  # noqa: BLE001 — поток не должен умирать молча
                log.warning("dashboard: цикл опроса не смог обновить панель: %s", exc)
            stop_event.wait(LOOP_POLL_INTERVAL_S)

    def _sync_pipeline(
        self,
        host,
        panel_key: str,
        size: tuple[int, int],
        poller: BridgePoller,
        render_fps: float,
        background: Image.Image | None,
    ) -> None:
        """Создаёт (или пересоздаёт при смене панели/размера) рендер и источник под панель."""
        if (
            self._driver is not None
            and self._panel_key == panel_key
            and self._panel_size == size
        ):
            return
        if self._driver is not None and self._driver.shown:
            # Панель сменилась или сменился её размер: старый оверлей снимаем.
            self._driver.update(None, False, None)
        renderer = self._make_renderer(size, background, render_fps)
        source = DashboardSource(
            poller, size, background, frame_renderer=renderer, fps=render_fps
        )
        frame_source = _BridgeFrameSource(source)
        self._source = source
        self._frame_source = frame_source
        self._driver = AdapterDriver(
            host.overlay, frame_source, key=_KEY, fps=render_fps
        )
        self._panel_key = panel_key
        self._panel_size = size
        log.info(
            "dashboard: панель %s, размер %s, fps=%g",
            panel_key, size, render_fps,
        )

    def _make_renderer(self, size, bg_image, fps):
        """Qt (PySide6) linear-indicator renderer by default; ``pillow`` for fallback.

        The Qt renderer is injected as the ``DashboardSource`` frame_renderer (a stateful
        callable). ``activity_linear_indicator`` (Widgets submodule) + PySide6 are lazy
        imports, so enabling Qt only needs them present in the trcc interpreter.
        """
        mode = os.environ.get("HARDWARESCREEN_RENDERER", "qt").strip().lower()
        if mode == "qt":
            from hardwarescreen.adapter.linear_dashboard import LinearDashboardRenderer

            fill_direction = os.environ.get(
                "HARDWARESCREEN_FILL_DIRECTION", "left_to_right"
            ).strip().lower()
            px_per_mm = _resolve_px_per_mm(
                size, _optional_float_env("HARDWARESCREEN_PX_PER_MM")
            )
            density = resolve_density(
                os.environ.get("HARDWARESCREEN_DENSITY"), 1.0
            )
            renderer_kwargs = {
                "fps": fps,
                "fill_direction": fill_direction,
                "layout": self._make_layout(px_per_mm, density),
                "bar_corner_fraction": _optional_float_env(
                    "HARDWARESCREEN_BAR_CORNER_FRACTION"
                ),
                "fill_corner_fraction": _optional_float_env(
                    "HARDWARESCREEN_FILL_CORNER_FRACTION"
                ),
                "value_palette_on": _color_palette_enabled(),
                "density": density,
                "font_family": os.environ.get(
                    "HARDWARESCREEN_FONT", "Spacetron"
                ).strip() or None,
                "label_font_family": os.environ.get(
                    "HARDWARESCREEN_LABEL_FONT", ""
                ).strip() or None,
                "text_bold": _env_flag("HARDWARESCREEN_TEXT_BOLD", True),
                "text_letter_spacing": _optional_float_env(
                    "HARDWARESCREEN_TEXT_LETTER_SPACING"
                ),
                "label_text_bold": _env_flag(
                    "HARDWARESCREEN_LABEL_TEXT_BOLD", True
                ),
                "label_text_bold_scale": _optional_float_env(
                    "HARDWARESCREEN_LABEL_TEXT_BOLD_SCALE"
                ),
            }
            if _composite_enabled():
                region = _composite_regions(size, px_per_mm)
                linear = LinearDashboardRenderer(
                    region["left_size"], background=None, **renderer_kwargs
                )
                log.info(
                    "dashboard: composite renderer (linear-left %s + gauge rings right)",
                    (region["left_size"],),
                )
                return CompositeDashboardRenderer(
                    linear, size, px_per_mm=px_per_mm,
                    value_palette_on=_color_palette_enabled(),
                    ring_start_corner_fraction=_ring_corner_fraction(
                        "HARDWARESCREEN_RING_START_CORNER_FRACTION",
                        renderer_kwargs["bar_corner_fraction"], 0.5,
                    ),
                    ring_end_corner_fraction=_ring_corner_fraction(
                        "HARDWARESCREEN_RING_END_CORNER_FRACTION",
                        renderer_kwargs["fill_corner_fraction"], 0.0,
                    ),
                    ring_max_gauges=_rings_max_gauges(COMPOSITE_RINGS_MAX_GAUGES),
                    ring_legend=_ring_legend_enabled(),
                    ring_legend_side=os.environ.get("HARDWARESCREEN_RINGS_LEGEND_SIDE"),
                )
            return LinearDashboardRenderer(size, background=bg_image, **renderer_kwargs)
        log.info("dashboard: using Pillow renderer (HARDWARESCREEN_RENDERER=%s)", mode)
        return None

    @staticmethod
    def _make_layout(px_per_mm: float, density: float = 1.0):
        """Velocity layout manager from the ``layout`` env / explicit geometry.

        ``HARDWARESCREEN_LAYOUT`` selects the way the columns are laid out:
        ``auto`` (default, fraction-derived size + dynamic gap), ``auto_gap`` (an
        explicit bar size with an auto-derived gap, way 1), or ``explicit_gap`` (an
        explicit bar size + explicit gap, way 2).  The size/gap come from the px env
        (``HARDWARESCREEN_BAR_SIZE`` / ``HARDWARESCREEN_GAP``) or, if set, from the
        mm env (``HARDWARESCREEN_BAR_SIZE_MM`` / ``HARDWARESCREEN_GAP_MM``) scaled by
        ``px_per_mm`` — так размеры можно задавать в миллиметрах независимо от
        разрешения панели.  Если заданы mm-размеры, раскладка считается явной.
        ``density`` — px-на-dp для зафиксированных дизайн-величин раскладки
        (отступ от края, клампы зазора, min толщина).
        """
        from hardwarescreen.adapter.layout import (
            AutoGapLayoutManager,
            ExplicitGapLayoutManager,
        )

        layout = os.environ.get("HARDWARESCREEN_LAYOUT", "auto").strip().lower()

        bar_size_mm = _optional_float_env("HARDWARESCREEN_BAR_SIZE_MM")
        gap_mm = _optional_float_env("HARDWARESCREEN_GAP_MM")
        padding_mm = _optional_float_env("HARDWARESCREEN_PADDING_MM")
        stack_align = os.environ.get(
            "HARDWARESCREEN_ALIGN", "center"
        ).strip().lower()
        bar_size = (
            round(bar_size_mm * px_per_mm)
            if bar_size_mm is not None
            else _optional_float_env("HARDWARESCREEN_BAR_SIZE")
        )
        gap = (
            round(gap_mm * px_per_mm)
            if gap_mm is not None
            else _optional_float_env("HARDWARESCREEN_GAP")
        )
        layout_kwargs = {"stack_align": stack_align, "density": density}
        if padding_mm is not None:
            layout_kwargs["padding_x"] = round(padding_mm * px_per_mm)
        if bar_size_mm is not None or gap_mm is not None:
            layout = "explicit_gap" if gap is not None else "auto_gap"

        if layout == "auto_gap":
            if bar_size is None:
                raise ValueError(
                    "auto_gap layout needs a bar size "
                    "(HARDWARESCREEN_BAR_SIZE or HARDWARESCREEN_BAR_SIZE_MM)"
                )
            return AutoGapLayoutManager(bar_size=bar_size, **layout_kwargs)
        if layout == "explicit_gap":
            if bar_size is None or gap is None:
                raise ValueError(
                    "explicit_gap layout needs a bar size and a gap"
                )
            return ExplicitGapLayoutManager(
                bar_size=bar_size, gap=gap, **layout_kwargs
            )
        if layout != "auto":
            raise ValueError(
                f"HARDWARESCREEN_LAYOUT must be 'auto', 'auto_gap' or 'explicit_gap', "
                f"got {layout!r}"
            )
        # "auto" — прежнее поведение (доля размера + динамический зазор): рендерер
        # сам подставляет SelectionLayoutManager, когда layout==None.
        return None

    def _load_background(self, path: str | None) -> Image.Image | None:
        if not path or not os.path.exists(path):
            return None
        try:
            img = Image.open(path)
            img.load()
            log.info("dashboard: overlaying gauges on theme frame %s (%s)", path, (img.size,))
            return img
        except Exception as exc:  # noqa: BLE001 - a bad theme frame must not kill the module
            log.warning("dashboard: cannot load background %s: %s", path, exc)
            return None

    def stop(self, host) -> None:
        """Останавливает поток опроса; оверлей снимает release() модуля или stop_sources."""
        stop_event = self._stop_event
        thread = self._thread
        if stop_event is not None:
            stop_event.set()
        if thread is not None and thread.is_alive():
            thread.join(timeout=THREAD_JOIN_TIMEOUT_S)
            if thread.is_alive():
                log.warning(
                    "dashboard: поток опроса не завершился за %.1f с",
                    THREAD_JOIN_TIMEOUT_S,
                )
        log.info("dashboard: stopped")

    def _disable(self, host) -> None:
        """Забывает состояние запуска; поток уже остановлен в stop()."""
        self._driver = None
        self._source = None
        self._frame_source = None
        self._poller = None
        self._stop_event = None
        self._thread = None
        self._panel_key = None
        self._panel_size = None
        self._background = None
        log.info("dashboard: disabled")


# --- Константы ---
# Частота отрисовки по умолчанию, если HARDWARESCREEN_RENDER_FPS не задан/неверен.
DEFAULT_RENDER_FPS = 8.0
# Период опроса моста и подключённых панелей, секунды.
LOOP_POLL_INTERVAL_S = 0.5
# Сколько ждать остановки потока опроса при выключении модуля, секунды.
THREAD_JOIN_TIMEOUT_S = 2.0

