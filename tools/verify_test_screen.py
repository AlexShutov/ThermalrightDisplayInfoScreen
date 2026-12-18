#!/usr/bin/env python3
"""Проверки «тестового экрана» (снимок test_screen.yaml).

Модуль содержит загрузку снимка, общие для лаунчера/проверки хелперы
(процессы, сокет, env демона, логи оверлея, HTTP к менеджеру, вызов trcc CLI)
и сами проверки ``verify`` без побочных эффектов. Точка входа для пользователя —
``tools/test_screen.py``.
"""
# SPDX-License-Identifier: MIT
from __future__ import annotations

import base64
import io
import json
import os
import re
import sqlite3
import subprocess
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.request import Request, urlopen

import psutil
import yaml
from PIL import Image

from hardwarescreen.adapter.dashboard import value_color

REPO_ROOT = Path(__file__).resolve().parent.parent


@dataclass(frozen=True)
class Snapshot:
    """Разобранный снимок тестового экрана с абсолютными путями."""

    repo_root: Path
    device_key: str
    theme: str
    brightness: int
    manager_url: str
    manager_health_url: str
    manager_config: Path
    manager_mode: str | None
    stubdata_config: Path
    state_file: Path
    module_source_dir: Path
    module_install_dir: Path
    preview_script: Path
    preview_enabled: bool
    theme_db_path: Path
    review_state_path: Path
    trcc_json_path: Path
    trcc_logs_dir: Path
    trcc_socket_path: Path
    app_venv: Path
    trcc_venv: Path
    runtime_log_dir: Path
    composite_env: dict[str, str]


@dataclass
class CheckResult:
    """Итог одной проверки: имя, PASS/FAIL и пояснение."""

    name: str
    passed: bool
    detail: str


@dataclass
class OverlayLogReport:
    """Что сказали последние логи демона про оверлей дашборда."""

    logs_dir_exists: bool
    enabled: bool
    enabled_ts: str | None
    show_count: int
    last_show_line: str | None
    last_show_ts: str | None
    last_end_line: str | None
    last_end_ts: str | None
    ended_after_show: bool

    @property
    def healthy(self) -> bool:
        """Есть enabled и show, и после последнего show не было end."""
        return self.enabled and self.show_count > 0 and not self.ended_after_show


def resolve_snapshot_path(raw: object, base: Path) -> Path:
    """Разворачивает ``~`` и считает относительный путь от *base*."""
    path = Path(str(raw)).expanduser()
    if not path.is_absolute():
        path = base / path
    return path.resolve()


def load_snapshot(path: Path | None = None) -> Snapshot:
    """Загружает YAML-снимок (по умолчанию ``test_screen.yaml`` в корне repo)."""
    repo_root = REPO_ROOT
    snapshot_path = path.resolve() if path is not None else (repo_root / "test_screen.yaml")
    if not snapshot_path.is_file():
        raise ValueError(f"снимок тестового экрана не найден: {snapshot_path}")
    try:
        data = yaml.safe_load(snapshot_path.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError as exc:
        raise ValueError(f"не удалось разобрать YAML снимка {snapshot_path}: {exc}") from exc

    def section(key: str) -> dict[str, Any]:
        value = data.get(key)
        if not isinstance(value, dict):
            raise ValueError(f"в снимке {snapshot_path} нет секции {key!r}")
        return value

    manager = section("manager")
    stubdata = section("stubdata")
    module = section("module")
    preview = section("preview")
    markers = section("theme_markers")
    trcc = section("trcc")
    runtime = section("runtime")

    device_key = data.get("device_key")
    theme = data.get("theme")
    if not isinstance(device_key, str) or not device_key:
        raise ValueError("в снимке не задан device_key")
    if not isinstance(theme, str) or not theme:
        raise ValueError("в снимке не задан theme")
    brightness = data.get("brightness", 100)
    if not isinstance(brightness, int) or isinstance(brightness, bool):
        raise ValueError("в снимке brightness должен быть целым числом")

    composite_env_raw = data.get("composite_env") or {}
    if not isinstance(composite_env_raw, dict):
        raise ValueError("в снимке composite_env должен быть словарём")
    composite_env = {str(key): str(value) for key, value in composite_env_raw.items()}

    mode = manager.get("mode")
    manager_mode = str(mode) if mode else None

    return Snapshot(
        repo_root=repo_root,
        device_key=device_key,
        theme=theme,
        brightness=brightness,
        manager_url=str(manager.get("url") or "").rstrip("/"),
        manager_health_url=str(manager.get("health_url") or ""),
        manager_config=resolve_snapshot_path(manager.get("config"), repo_root),
        manager_mode=manager_mode,
        stubdata_config=resolve_snapshot_path(stubdata.get("config"), repo_root),
        state_file=resolve_snapshot_path(data.get("state_file"), repo_root),
        module_source_dir=resolve_snapshot_path(module.get("source_dir"), repo_root),
        module_install_dir=resolve_snapshot_path(module.get("install_dir"), repo_root),
        preview_script=resolve_snapshot_path(preview.get("script"), repo_root),
        preview_enabled=bool(preview.get("enabled", False)),
        theme_db_path=resolve_snapshot_path(markers.get("db_path"), repo_root),
        review_state_path=resolve_snapshot_path(markers.get("review_state_path"), repo_root),
        trcc_json_path=resolve_snapshot_path(trcc.get("json_path"), repo_root),
        trcc_logs_dir=resolve_snapshot_path(trcc.get("logs_dir"), repo_root),
        trcc_socket_path=resolve_snapshot_path(trcc.get("socket_path"), repo_root),
        app_venv=resolve_snapshot_path(runtime.get("app_venv"), repo_root),
        trcc_venv=resolve_snapshot_path(runtime.get("trcc_venv"), repo_root),
        runtime_log_dir=resolve_snapshot_path(runtime.get("log_dir"), repo_root),
        composite_env=composite_env,
    )


def child_environment(snapshot: Snapshot) -> dict[str, str]:
    """Env для дочерних процессов стека: текущий env + композит + STATE_FILE."""
    environment = dict(os.environ)
    environment.update(snapshot.composite_env)
    environment["HARDWARESCREEN_STATE_FILE"] = str(snapshot.state_file)
    return environment


def background_path_from_device(device: dict[str, Any]) -> str:
    """Путь фона устройства из конфига trcc.

    Новая схема хранит выбор в ``background`` (``{"kind": ..., "path": ...}``),
    старая — в ``background_path``; читаем обе.
    """
    background = device.get("background")
    if isinstance(background, dict):
        path = background.get("path")
        if path:
            return str(path)
    return str(device.get("background_path") or "")


def read_json(path: Path) -> dict[str, Any] | None:
    """Читает JSON-объект из *path*; ``None`` при отсутствии/ошибке."""
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return payload if isinstance(payload, dict) else None


def read_state(snapshot: Snapshot) -> dict[str, Any] | None:
    """Читает атомарный файл состояния моста менеджера."""
    return read_json(snapshot.state_file)


def http_get_json(url: str, timeout: float | None = None) -> dict[str, Any] | None:
    """GET JSON без исключений: ``None`` при недоступности/невалидном ответе."""
    if not url:
        return None
    if timeout is None:
        timeout = HTTP_GET_TIMEOUT_S
    try:
        with urlopen(url, timeout=timeout) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except Exception:
        return None
    return payload if isinstance(payload, dict) else None


def post_json(url: str, payload: dict[str, Any], timeout: float | None = None) -> dict[str, Any]:
    """POST JSON в менеджер; бросает исключение при ошибке/не-JSON."""
    if timeout is None:
        timeout = POST_DEFAULT_TIMEOUT_S
    request = Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urlopen(request, timeout=timeout) as response:
        body = response.read().decode("utf-8")
    parsed = json.loads(body) if body else {}
    if not isinstance(parsed, dict):
        raise ValueError(f"неожиданный ответ {url}: {body!r}")
    return parsed


def run_trcc(
    snapshot: Snapshot,
    cli_args: list[str],
    timeout: float = 20.0,
) -> subprocess.CompletedProcess[str]:
    """Запускает ``.venv-trcc/bin/trcc`` с env снимка (демон уже наш)."""
    trcc_cli = snapshot.trcc_venv / "bin" / "trcc"
    return subprocess.run(
        [str(trcc_cli), *cli_args],
        cwd=str(snapshot.repo_root),
        env=child_environment(snapshot),
        capture_output=True,
        text=True,
        check=False,
        timeout=timeout,
    )


def _is_trcc_daemon_cmdline(cmdline: list[str]) -> bool:
    """Настоящий процесс ``trcc daemon`` (python -m trcc daemon или скрипт trcc)."""
    for index in range(len(cmdline) - 1):
        if cmdline[index + 1] != "daemon":
            continue
        token = cmdline[index]
        if token == "trcc" or Path(token).name == "trcc":
            return True
    return False


def find_daemon_processes() -> list[int]:
    """PID всех процессов ``trcc daemon`` (обёртки-шеллы не считаются)."""
    pids: list[int] = []
    for proc in psutil.process_iter(["pid", "cmdline"]):
        cmdline = proc.info.get("cmdline") or []
        if _is_trcc_daemon_cmdline(cmdline):
            pids.append(int(proc.info["pid"]))
    return sorted(pids)


def find_socket_owner(socket_path: Path) -> int | None:
    """PID процесса, держащего unix-сокет *socket_path* (lsof, затем /proc)."""
    if not socket_path.exists():
        return None
    owner = _socket_owner_via_lsof(socket_path)
    if owner is not None:
        return owner
    return _socket_owner_via_proc(socket_path)


def _socket_owner_via_lsof(socket_path: Path) -> int | None:
    try:
        result = subprocess.run(
            ["lsof", "-t", str(socket_path)],
            capture_output=True,
            text=True,
            check=False,
            timeout=SOCKET_LOOKUP_TIMEOUT_S,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    for line in result.stdout.splitlines():
        stripped = line.strip()
        if stripped.isdigit():
            return int(stripped)
    return None


def _socket_owner_via_proc(socket_path: Path) -> int | None:
    """Linux-фолбэк без lsof: ищем inode сокета в /proc/net/unix и его держателя."""
    try:
        lines = Path("/proc/net/unix").read_text(encoding="utf-8").splitlines()[1:]
    except OSError:
        return None
    inode: str | None = None
    for line in lines:
        columns = line.split()
        if len(columns) >= UNIX_SOCKET_COLUMNS and columns[-1] == str(socket_path):
            inode = columns[UNIX_SOCKET_INODE_COLUMN]
            break
    if inode is None:
        return None
    target = f"socket:[{inode}]"
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        fd_dir = entry / "fd"
        try:
            for fd_entry in fd_dir.iterdir():
                try:
                    if os.readlink(fd_entry) == target:
                        return int(entry.name)
                except OSError:
                    continue
        except OSError:
            continue
    return None


def process_environ(pid: int) -> dict[str, str] | None:
    """Env процесса через psutil (macOS и Linux); ``None`` если недоступен."""
    try:
        return psutil.Process(pid).environ()
    except (psutil.Error, OSError):
        return None


def _resolve_state_env_path(raw_state: str, snapshot: Snapshot) -> Path:
    path = Path(os.path.expanduser(raw_state))
    if not path.is_absolute():
        path = snapshot.repo_root / path
    return path.resolve()


def daemon_env_issues(
    pid: int,
    snapshot: Snapshot,
    *,
    require_state_exists: bool = True,
) -> list[str]:
    """Расхождения env демона со снимком (пустой список = всё совпадает)."""
    environment = process_environ(pid)
    if environment is None:
        return [f"не удалось прочитать env процесса pid={pid}"]
    issues: list[str] = []
    for key, expected in snapshot.composite_env.items():
        actual = environment.get(key)
        if actual != expected:
            issues.append(f"{key}={actual!r} (ожидается {expected!r})")
    raw_state = environment.get("HARDWARESCREEN_STATE_FILE")
    if not raw_state:
        issues.append("HARDWARESCREEN_STATE_FILE отсутствует")
    else:
        actual_path = _resolve_state_env_path(raw_state, snapshot)
        if actual_path != snapshot.state_file.resolve():
            issues.append(
                f"HARDWARESCREEN_STATE_FILE={raw_state!r} "
                f"(ожидается {str(snapshot.state_file)!r})"
            )
        elif require_state_exists and not actual_path.exists():
            issues.append(f"файл состояния не существует: {actual_path}")
    return issues


def process_cwd(proc: psutil.Process) -> Path | None:
    """cwd процесса, если доступен."""
    try:
        return Path(proc.cwd()).resolve()
    except (psutil.Error, OSError):
        return None


def _cmdline_tokens(proc: psutil.Process) -> list[str]:
    try:
        return proc.cmdline()
    except (psutil.Error, OSError):
        return []


def _matches_manager_cmdline(cmdline: list[str]) -> bool:
    for index, token in enumerate(cmdline):
        if Path(token).name == "hardwarescreen-manager":
            return True
        if token == "manager" and index > 0 and cmdline[index - 1] == "-m":
            return True
    return False


def _matches_stubdata_cmdline(cmdline: list[str]) -> bool:
    for index, token in enumerate(cmdline):
        if Path(token).name == "hardwarescreen-stubdata":
            return True
        if token == "stubdata" and index > 0 and cmdline[index - 1] == "-m":
            return True
    return False


def _matches_preview_cmdline(cmdline: list[str], script_name: str) -> bool:
    return any(Path(token).name == script_name for token in cmdline)


def find_stack_processes(snapshot: Snapshot, kind: str) -> list[int]:
    """PID процессов нашего стека из этого репозитория: manager/stubdata/preview."""
    pids: list[int] = []
    repo_root = snapshot.repo_root.resolve()
    for proc in psutil.process_iter(["pid"]):
        cmdline = _cmdline_tokens(proc)
        if not cmdline:
            continue
        if kind == "manager":
            matched = _matches_manager_cmdline(cmdline)
        elif kind == "stubdata":
            matched = _matches_stubdata_cmdline(cmdline)
        elif kind == "preview":
            matched = _matches_preview_cmdline(cmdline, snapshot.preview_script.name)
        else:
            matched = False
        if not matched:
            continue
        cwd = process_cwd(proc)
        if cwd == repo_root:
            pids.append(int(proc.pid))
    return sorted(pids)


def daemon_start_timestamp(pid: int) -> str | None:
    """Локальная метка старта процесса в формате логов trcc (мс)."""
    try:
        started = psutil.Process(pid).create_time()
    except (psutil.Error, OSError):
        return None
    moment = datetime.fromtimestamp(started)
    return moment.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3]


def stop_process(pid: int, timeout: float | None = None) -> bool:
    """SIGTERM с ожиданием, затем SIGKILL; True если процесс остановлен."""
    if timeout is None:
        timeout = STOP_TERMINATE_TIMEOUT_S
    try:
        proc = psutil.Process(pid)
    except psutil.NoSuchProcess:
        return True
    try:
        proc.terminate()
    except psutil.NoSuchProcess:
        return True
    try:
        proc.wait(timeout=timeout)
        return True
    except psutil.TimeoutExpired:
        pass
    except psutil.Error:
        return False
    try:
        proc.kill()
        proc.wait(timeout=STOP_FORCE_TIMEOUT_S)
        return True
    except psutil.Error:
        return False


_LOG_FILENAME_PREFIXES = ("trcc.log", "trcc.latest.log")
_LOG_IGNORED_SUFFIXES = (".lock", ".run")
_LINE_TIMESTAMP_RE = re.compile(r"^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3})\s")


def _log_files(logs_dir: Path) -> list[Path]:
    if not logs_dir.is_dir():
        return []
    files: list[Path] = []
    for entry in logs_dir.iterdir():
        if not entry.is_file():
            continue
        if not entry.name.startswith(_LOG_FILENAME_PREFIXES):
            continue
        if entry.name.endswith(_LOG_IGNORED_SUFFIXES):
            continue
        files.append(entry)
    return files


def _read_log_tail(path: Path, tail_bytes: int | None) -> str:
    try:
        size = path.stat().st_size
        with path.open("rb") as handle:
            if tail_bytes is not None and size > tail_bytes:
                handle.seek(size - tail_bytes)
            raw = handle.read()
    except OSError:
        return ""
    return raw.decode("utf-8", errors="replace")


def _line_timestamp(line: str) -> str | None:
    match = _LINE_TIMESTAMP_RE.match(line)
    return match.group(1) if match else None


def _line_is_overlay_show(line: str, device_key: str) -> bool:
    if f"overlay.show: dashboard on {device_key}" in line:
        return True
    return f"show_overlay: {device_key} <-" in line


def _line_is_overlay_end(line: str, device_key: str) -> bool:
    if f"overlay.end: dashboard on {device_key}" in line:
        return True
    return f"end_overlay: {device_key} " in line


def analyze_overlay_logs(
    logs_dir: Path,
    device_key: str,
    *,
    since: str | None = None,
    tail_bytes: int | None = None,
) -> OverlayLogReport:
    """Собирает события оверлея из файлов логов trcc (опционально хвост)."""
    files = _log_files(logs_dir)
    if not files:
        return OverlayLogReport(
            logs_dir_exists=logs_dir.is_dir(),
            enabled=False,
            enabled_ts=None,
            show_count=0,
            last_show_line=None,
            last_show_ts=None,
            last_end_line=None,
            last_end_ts=None,
            ended_after_show=False,
        )
    enabled = False
    enabled_ts: str | None = None
    events: dict[tuple[str, str], str] = {}
    for path in files:
        text = _read_log_tail(path, tail_bytes)
        for line in text.splitlines():
            timestamp = _line_timestamp(line)
            if since is not None and timestamp is not None and timestamp < since:
                continue
            if "dashboard: enabled (state_file=" in line:
                enabled = True
                enabled_ts = timestamp or enabled_ts
            if timestamp is None:
                continue
            if _line_is_overlay_show(line, device_key):
                events[(timestamp, "show")] = line
            elif _line_is_overlay_end(line, device_key):
                events[(timestamp, "end")] = line
    ordered = sorted(events.items(), key=lambda item: (item[0][0], item[0][1]))
    show_entries = [entry for entry in ordered if entry[0][1] == "show"]
    end_entries = [entry for entry in ordered if entry[0][1] == "end"]
    last_show = show_entries[-1] if show_entries else None
    last_end = end_entries[-1] if end_entries else None
    ended_after_show = False
    if last_show is not None and last_end is not None:
        ended_after_show = (last_end[0][0], last_end[0][1]) > (
            last_show[0][0],
            last_show[0][1],
        )
    return OverlayLogReport(
        logs_dir_exists=True,
        enabled=enabled,
        enabled_ts=enabled_ts,
        show_count=len(show_entries),
        last_show_line=last_show[1] if last_show else None,
        last_show_ts=last_show[0][0] if last_show else None,
        last_end_line=last_end[1] if last_end else None,
        last_end_ts=last_end[0][0] if last_end else None,
        ended_after_show=ended_after_show,
    )


def expected_gauge_colors(
    setup: list[dict[str, Any]],
    values: dict[str, Any],
) -> list[tuple[str, tuple[int, int, int]]]:
    """Ожидаемые цвета заливок гейджей: ``(id, value_color(доля))`` в порядке setup."""
    result: list[tuple[str, tuple[int, int, int]]] = []
    for gauge in setup:
        if not isinstance(gauge, dict):
            continue
        gauge_id = str(gauge.get("id", ""))
        raw_value = values.get(gauge_id)
        if not isinstance(raw_value, (int, float)) or isinstance(raw_value, bool):
            continue
        vmin = float(gauge.get("min", 0.0))
        vmax = float(gauge.get("max", 100.0))
        denominator = vmax - vmin
        fraction = ((raw_value - vmin) / denominator) if denominator > 0 else 0.0
        fraction = max(0.0, min(1.0, fraction))
        result.append((gauge_id, tuple(value_color(fraction))))
    return result


def _color_near(
    pixel: tuple[int, int, int],
    target: tuple[int, int, int],
    tolerance: int,
) -> bool:
    return (
        abs(pixel[0] - target[0]) <= tolerance
        and abs(pixel[1] - target[1]) <= tolerance
        and abs(pixel[2] - target[2]) <= tolerance
    )


def _count_matching_pixels(
    image: Image.Image,
    target: tuple[int, int, int],
    *,
    zone: str,
) -> int:
    """Сколько пикселей зоны близки к цвету *target* (ранний выход по порогу)."""
    width, height = image.size
    pixels = image.load()
    if zone == "columns":
        max_x = min(width, COLUMN_ZONE_MAX_X)
        count = 0
        for y in range(height):
            for x in range(max_x):
                pixel = pixels[x, y]
                if _color_near(pixel, target, COLOR_TOLERANCE):
                    count += 1
                    if count >= MIN_PIXELS_PER_GAUGE:
                        return count
        return count
    center_x, center_y = RING_ZONE_CENTER
    radius_min_sq = RING_ZONE_RADIUS_MIN ** 2
    radius_max_sq = RING_ZONE_RADIUS_MAX ** 2
    count = 0
    y_start = max(0, center_y - RING_ZONE_RADIUS_MAX)
    y_end = min(height, center_y + RING_ZONE_RADIUS_MAX + 1)
    x_start = max(0, center_x - RING_ZONE_RADIUS_MAX)
    x_end = min(width, center_x + RING_ZONE_RADIUS_MAX + 1)
    for y in range(y_start, y_end):
        dy = y - center_y
        for x in range(x_start, x_end):
            dx = x - center_x
            distance_sq = dx * dx + dy * dy
            if distance_sq < radius_min_sq or distance_sq > radius_max_sq:
                continue
            pixel = pixels[x, y]
            if _color_near(pixel, target, COLOR_TOLERANCE):
                count += 1
                if count >= MIN_PIXELS_PER_GAUGE:
                    return count
    return count


def _matched_gauge_ids(
    image: Image.Image,
    expected_colors: list[tuple[str, tuple[int, int, int]]],
    *,
    zone: str,
) -> list[str]:
    matched: list[str] = []
    for gauge_id, color in expected_colors:
        pixels = _count_matching_pixels(image, color, zone=zone)
        if pixels >= MIN_PIXELS_PER_GAUGE:
            matched.append(gauge_id)
    return matched


def _decode_preview_payload(payload: dict[str, Any]) -> bytes | None:
    image_field = payload.get("image")
    if isinstance(image_field, dict):
        encoded = image_field.get("__bytes__")
    elif isinstance(image_field, str):
        encoded = image_field
    else:
        encoded = None
    if not isinstance(encoded, str) or not encoded:
        return None
    try:
        return base64.b64decode(encoded)
    except (ValueError, TypeError):
        return None


def _check_daemon_exclusive(snapshot: Snapshot) -> CheckResult:
    daemons = find_daemon_processes()
    owner = find_socket_owner(snapshot.trcc_socket_path)
    name = "демон trcc эксклюзивен"
    if not daemons:
        return CheckResult(name, False, "процесс trcc daemon не найден")
    if len(daemons) > 1:
        return CheckResult(name, False, f"запущено несколько trcc daemon: pids={daemons}")
    daemon_pid = daemons[0]
    if owner is None:
        return CheckResult(
            name,
            False,
            f"сокет {snapshot.trcc_socket_path} не занят (ожидался демон pid={daemon_pid})",
        )
    if owner != daemon_pid:
        return CheckResult(
            name,
            False,
            f"сокет принадлежит pid={owner}, а демон pid={daemon_pid} — чужой/лишний демон",
        )
    issues = daemon_env_issues(daemon_pid, snapshot, require_state_exists=True)
    if issues:
        return CheckResult(
            name,
            False,
            f"env демона pid={daemon_pid} не совпадает со снимком: " + "; ".join(issues),
        )
    return CheckResult(
        name,
        True,
        f"один trcc daemon pid={daemon_pid}, владеет сокетом, env со снимком, state_file есть",
    )


def _check_trcc_config(snapshot: Snapshot) -> CheckResult:
    name = "конфиг trcc: модуль dashboard включён"
    config = read_json(snapshot.trcc_json_path)
    if config is None:
        return CheckResult(name, False, f"не читается {snapshot.trcc_json_path}")
    app_section = config.get("app")
    app_section = app_section if isinstance(app_section, dict) else {}
    modules = app_section.get("modules")
    modules = modules if isinstance(modules, dict) else {}
    devices = config.get("devices")
    devices = devices if isinstance(devices, dict) else {}
    device = devices.get(snapshot.device_key)
    device = device if isinstance(device, dict) else {}
    problems: list[str] = []
    module_overlay = device.get("module_overlay")
    if module_overlay != "dashboard":
        problems.append(f"devices[{snapshot.device_key}].module_overlay={module_overlay!r}")
    if modules.get("dashboard") is not True:
        problems.append(f"app.modules.dashboard={modules.get('dashboard')!r}")
    if app_section.get("developer_mode") is not True:
        problems.append(f"app.developer_mode={app_section.get('developer_mode')!r}")
    if problems:
        return CheckResult(name, False, "; ".join(problems))
    return CheckResult(
        name,
        True,
        "module_overlay=dashboard, modules.dashboard=true, developer_mode=true",
    )


def _check_overlay_logs(snapshot: Snapshot) -> CheckResult:
    name = "лог демона: оверлей показан и не закрыт"
    if not snapshot.trcc_logs_dir.is_dir():
        return CheckResult(name, False, f"каталог логов отсутствует: {snapshot.trcc_logs_dir}")
    daemons = find_daemon_processes()
    since: str | None = None
    if len(daemons) == 1:
        since = daemon_start_timestamp(daemons[0])
    report = analyze_overlay_logs(
        snapshot.trcc_logs_dir,
        snapshot.device_key,
        since=since,
    )
    problems: list[str] = []
    if not report.enabled:
        problems.append("нет строки 'dashboard: enabled (state_file=...)'")
    if report.show_count == 0:
        problems.append(
            f"нет 'overlay.show: dashboard on {snapshot.device_key}' / "
            f"'show_overlay: {snapshot.device_key}'"
        )
    if report.ended_after_show:
        problems.append(
            f"после последнего overlay.show был overlay.end ({report.last_end_ts}): "
            f"{report.last_end_line}"
        )
    if problems:
        return CheckResult(name, False, "; ".join(problems))
    return CheckResult(
        name,
        True,
        "dashboard: enabled и overlay.show "
        f"(последний {report.last_show_ts}), overlay.end после нет",
    )


def _our_daemon_pid(snapshot: Snapshot) -> int | None:
    daemons = find_daemon_processes()
    if len(daemons) != 1:
        return None
    daemon_pid = daemons[0]
    owner = find_socket_owner(snapshot.trcc_socket_path)
    if owner != daemon_pid:
        return None
    if daemon_env_issues(daemon_pid, snapshot, require_state_exists=True):
        return None
    return daemon_pid


def _check_trcc_status(snapshot: Snapshot) -> CheckResult:
    name = "trcc status: панель на теме снимка, оверлей включён"
    if _our_daemon_pid(snapshot) is None:
        return CheckResult(
            name,
            False,
            "на сокете не наш демон со снимковым env — CLI не вызываю (без побочных эффектов)",
        )
    try:
        result = run_trcc(snapshot, ["status", "--json"], timeout=TRCC_STATUS_TIMEOUT_S)
    except (OSError, subprocess.SubprocessError) as exc:
        return CheckResult(name, False, f"trcc status не выполнился: {exc}")
    if result.returncode != 0:
        return CheckResult(
            name,
            False,
            f"trcc status rc={result.returncode}: {result.stdout.strip()} {result.stderr.strip()}",
        )
    try:
        status = json.loads(result.stdout)
    except ValueError:
        return CheckResult(name, False, "trcc status --json вернул не JSON")
    lcd_devices = status.get("lcd_devices") if isinstance(status, dict) else None
    if not isinstance(lcd_devices, list) or not lcd_devices:
        return CheckResult(name, False, "в статусе нет lcd_devices")
    lcd = lcd_devices[0] if isinstance(lcd_devices[0], dict) else {}
    config = read_json(snapshot.trcc_json_path) or {}
    devices = config.get("devices") if isinstance(config.get("devices"), dict) else {}
    config_device = devices.get(snapshot.device_key) if isinstance(devices, dict) else {}
    config_device = config_device if isinstance(config_device, dict) else {}
    background_path = (
        lcd.get("background_file")
        or lcd.get("background_path")
        or background_path_from_device(config_device)
    )
    expected_suffix = f"{snapshot.theme}.mp4"
    problems: list[str] = []
    if lcd.get("key") != snapshot.device_key:
        problems.append(f"lcd_devices[0].key={lcd.get('key')!r}")
    if lcd.get("overlay_enabled") is not True:
        problems.append(f"overlay_enabled={lcd.get('overlay_enabled')!r}")
    brightness = lcd.get("brightness")
    if brightness != snapshot.brightness:
        problems.append(f"brightness={brightness!r} (ожидается {snapshot.brightness})")
    if not str(background_path).endswith(expected_suffix):
        problems.append(
            f"background_path={background_path!r} (ожидается окончание {expected_suffix!r})"
        )
    if problems:
        return CheckResult(name, False, "; ".join(problems))
    return CheckResult(
        name,
        True,
        f"key={snapshot.device_key}, overlay_enabled=true, brightness={brightness}, "
        f"фон .../{expected_suffix}",
    )


def _check_manager(snapshot: Snapshot) -> CheckResult:
    name = "менеджер: health ok, seq растёт, state заполнен"
    health = http_get_json(snapshot.manager_health_url)
    if health is None:
        return CheckResult(name, False, f"нет ответа от {snapshot.manager_health_url}")
    problems: list[str] = []
    if health.get("status") != "ok":
        problems.append(f"status={health.get('status')!r}")
    first_seq = health.get("seq")
    if not isinstance(first_seq, int) or isinstance(first_seq, bool) or first_seq <= 0:
        problems.append(f"seq={first_seq!r} (ожидается > 0)")
    state = read_state(snapshot)
    if state is None:
        problems.append(f"нет файла состояния {snapshot.state_file}")
    else:
        setup = state.get("setup")
        values = state.get("values")
        if not isinstance(setup, list) or not setup:
            problems.append("setup пуст/не список")
        if not isinstance(values, dict) or not values:
            problems.append("values пуст/не словарь")
    if problems:
        return CheckResult(name, False, "; ".join(problems))
    assert isinstance(first_seq, int)
    latest_seq = first_seq
    deadline = time.monotonic() + MANAGER_SEQ_GROWTH_WAIT_S
    while time.monotonic() < deadline:
        time.sleep(SEQ_POLL_INTERVAL_S)
        current = http_get_json(snapshot.manager_health_url, timeout=HEALTH_TIMEOUT_S)
        current_seq = current.get("seq") if current else None
        if isinstance(current_seq, int) and not isinstance(current_seq, bool):
            latest_seq = current_seq
            if current_seq > first_seq:
                break
    if latest_seq <= first_seq:
        return CheckResult(
            name,
            False,
            f"seq не вырос за {MANAGER_SEQ_GROWTH_WAIT_S:.0f} с (seq={first_seq})",
        )
    setup_count = len(state.get("setup") or [])
    values_count = len(state.get("values") or {})
    return CheckResult(
        name,
        True,
        f"health ok, seq {first_seq}->{latest_seq}, setup={setup_count}, values={values_count}",
    )


def _check_preview_overlay(snapshot: Snapshot) -> CheckResult:
    name = "кадр панели: оверлей дашборда виден (столбцы и кольца)"
    if _our_daemon_pid(snapshot) is None:
        return CheckResult(
            name,
            False,
            "на сокете не наш демон со снимковым env — BuildPreview не вызываю",
        )
    last_problem = "проверка не выполнялась"
    for attempt in range(PREVIEW_MATCH_ATTEMPTS):
        state_before = read_state(snapshot)
        if state_before is None:
            return CheckResult(name, False, f"нет файла состояния {snapshot.state_file}")
        setup = state_before.get("setup")
        values = state_before.get("values")
        if not isinstance(setup, list) or not setup or not isinstance(values, dict) or not values:
            return CheckResult(name, False, "в state нет непустых setup/values")
        try:
            result = run_trcc(
                snapshot,
                [
                    "dispatch",
                    "BuildPreview",
                    f"key={snapshot.device_key}",
                    "encode=png",
                    "--json",
                ],
                timeout=PREVIEW_BUILD_TIMEOUT_S,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            return CheckResult(name, False, f"BuildPreview не выполнился: {exc}")
        if result.returncode != 0:
            return CheckResult(
                name,
                False,
                f"BuildPreview rc={result.returncode}: "
                f"{result.stdout.strip()} {result.stderr.strip()}",
            )
        try:
            payload = json.loads(result.stdout)
        except ValueError:
            return CheckResult(name, False, "BuildPreview вернул не JSON")
        if not isinstance(payload, dict) or payload.get("ok") is not True:
            message = payload.get("message") if isinstance(payload, dict) else None
            return CheckResult(name, False, f"BuildPreview ok!=true: {message!r}")
        image_bytes = _decode_preview_payload(payload)
        if not image_bytes:
            return CheckResult(name, False, "BuildPreview не вернул PNG-байты")
        try:
            image = Image.open(io.BytesIO(image_bytes)).convert("RGB")
        except Exception as exc:
            return CheckResult(name, False, f"PNG превью не декодируется: {exc}")
        state_after = read_state(snapshot)
        if state_after is not None and state_after.get("seq") != state_before.get("seq"):
            last_problem = "значения изменились во время BuildPreview — повторяю"
            time.sleep(PREVIEW_RETRY_SLEEP_S)
            continue
        expected = expected_gauge_colors(setup, values)
        ring_expected = expected[:RING_GAUGE_COUNT_DEFAULT]
        left_matched = _matched_gauge_ids(image, expected, zone="columns")
        ring_matched = _matched_gauge_ids(image, ring_expected, zone="rings")
        ring_matched_set = set(ring_matched)
        common_matched = [gauge_id for gauge_id in left_matched if gauge_id in ring_matched_set]
        if (
            len(left_matched) >= MIN_MATCHED_GAUGES
            and len(ring_matched) >= MIN_MATCHED_GAUGES
            and len(common_matched) >= MIN_MATCHED_GAUGES
        ):
            return CheckResult(
                name,
                True,
                f"столбцы={left_matched}, кольца={ring_matched}, общие={common_matched} "
                f"(seq={state_before.get('seq')})",
            )
        last_problem = (
            f"совпадений мало: столбцы={left_matched}, кольца={ring_matched}, "
            f"общие={common_matched} (попытка {attempt + 1}/{PREVIEW_MATCH_ATTEMPTS})"
        )
        time.sleep(PREVIEW_RETRY_SLEEP_S)
    return CheckResult(name, False, last_problem)


def _check_preview_process(snapshot: Snapshot) -> CheckResult:
    name = "конфигуратор темы запущен"
    if not snapshot.preview_enabled:
        return CheckResult(name, True, "выключен в снимке — проверка не требуется")
    if not snapshot.preview_script.is_file():
        return CheckResult(name, False, f"скрипт не найден: {snapshot.preview_script}")
    pids = find_stack_processes(snapshot, "preview")
    if not pids:
        return CheckResult(name, False, f"процесс {snapshot.preview_script.name} не запущен")
    return CheckResult(name, True, f"{snapshot.preview_script.name} жив (pid={pids[0]})")


def run_verification(snapshot: Snapshot) -> bool:
    """Печатает PASS/FAIL по всем проверкам и возвращает True при полном PASS."""
    checks = [
        _check_daemon_exclusive,
        _check_trcc_config,
        _check_overlay_logs,
        _check_trcc_status,
        _check_manager,
        _check_preview_overlay,
        _check_preview_process,
    ]
    results: list[CheckResult] = []
    print("== Проверка тестового экрана ==", flush=True)
    for check in checks:
        result = check(snapshot)
        results.append(result)
        status = "PASS" if result.passed else "FAIL"
        print(f"{status}: {result.name} — {result.detail}", flush=True)
    passed = sum(1 for result in results if result.passed)
    failed = len(results) - passed
    verdict = "ВСЁ ПРОЙДЕНО" if failed == 0 else "ЕСТЬ ПРОВАЛЫ"
    print(f"ИТОГ: {passed} PASS, {failed} FAIL — {verdict}", flush=True)
    return failed == 0


def ensure_theme_marker_schema(conn: sqlite3.Connection) -> None:
    """Создаёт таблицу current_theme по схеме theme_db.py, если её нет."""
    conn.execute(
        "CREATE TABLE IF NOT EXISTS current_theme ("
        "id INTEGER PRIMARY KEY CHECK (id = 1), "
        "tid TEXT NOT NULL, "
        "brightness INTEGER DEFAULT 100, "
        "video_path TEXT, "
        "updated_at TEXT)"
    )


def upsert_current_theme(
    db_path: Path,
    tid: str,
    brightness: int,
) -> None:
    """Синхронизирует строку current_theme (id=1) в themes.db снимка."""
    conn = sqlite3.connect(str(db_path), timeout=SQLITE_TIMEOUT_S)
    try:
        conn.execute(f"PRAGMA busy_timeout={SQLITE_BUSY_TIMEOUT_MS}")
        ensure_theme_marker_schema(conn)
        updated_at = datetime.now(timezone.utc).isoformat()
        conn.execute(
            "INSERT INTO current_theme (id, tid, brightness, video_path, updated_at) "
            "VALUES (1, ?, ?, NULL, ?) "
            "ON CONFLICT(id) DO UPDATE SET "
            "tid=excluded.tid, brightness=excluded.brightness, "
            "video_path=NULL, updated_at=excluded.updated_at",
            (tid, brightness, updated_at),
        )
        conn.commit()
    finally:
        conn.close()


# --- Константы ---
# Зоны кадра панели для проверки оверлея: столбцы линейного слева и кольца справа.
COLUMN_ZONE_MAX_X = 620
RING_ZONE_CENTER = (1700, 220)
RING_ZONE_RADIUS_MIN = 60
RING_ZONE_RADIUS_MAX = 212
RING_GAUGE_COUNT_DEFAULT = 4
COLOR_TOLERANCE = 12
MIN_PIXELS_PER_GAUGE = 30
MIN_MATCHED_GAUGES = 2
PREVIEW_MATCH_ATTEMPTS = 4
PREVIEW_RETRY_SLEEP_S = 0.6
PREVIEW_BUILD_TIMEOUT_S = 25.0
TRCC_STATUS_TIMEOUT_S = 20.0
HEALTH_TIMEOUT_S = 2.0
MANAGER_SEQ_GROWTH_WAIT_S = 8.0
SEQ_POLL_INTERVAL_S = 0.75
SOCKET_LOOKUP_TIMEOUT_S = 5.0
STOP_FORCE_TIMEOUT_S = 5.0
SQLITE_TIMEOUT_S = 5.0
SQLITE_BUSY_TIMEOUT_MS = 5000
UNIX_SOCKET_COLUMNS = 7
UNIX_SOCKET_INODE_COLUMN = 6
HTTP_GET_TIMEOUT_S = 2.0
POST_DEFAULT_TIMEOUT_S = 10.0
STOP_TERMINATE_TIMEOUT_S = 8.0
