#!/usr/bin/env python3
"""Единая точка входа «тестового экрана»: ``up | verify | down``.

``up`` поднимает ровно снимок ``test_screen.yaml`` (модуль дашборда, наш
эксклюзивный ``trcc daemon`` с env композита, менеджер, stubdata, тему и её
маркеры, конфигуратор), затем выполняет ``verify``. ``verify`` проверяет стек
без побочных эффектов. ``down`` аккуратно останавливает наш стек.

Пример:
    .venv/bin/python tools/test_screen.py up
    .venv/bin/python tools/test_screen.py verify
    .venv/bin/python tools/test_screen.py down
"""
# SPDX-License-Identifier: MIT
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import psutil
import verify_test_screen as screen_check
from verify_test_screen import Snapshot, load_snapshot


class ScreenError(RuntimeError):
    """Понятная ошибка лаунчера с ненулевым кодом возврата."""


def log_step(message: str) -> None:
    """Печатает шаг лаунчера."""
    print(f"[test_screen] {message}", flush=True)


def log_fail(message: str) -> None:
    """Печатает ошибку лаунчера в stderr."""
    print(f"[test_screen] ОШИБКА: {message}", file=sys.stderr, flush=True)


def log_tail(path: Path, max_lines: int | None = None) -> str:
    """Последние строки лога процесса для диагностики."""
    if max_lines is None:
        max_lines = LOG_TAIL_MAX_LINES
    try:
        raw = path.read_bytes()[-LOG_TAIL_READ_BYTES:]
    except OSError:
        return "<лог недоступен>"
    lines = raw.decode("utf-8", errors="replace").splitlines()
    return " | ".join(lines[-max_lines:]) or "<лог пуст>"


def start_detached(
    command: list[str],
    snapshot: Snapshot,
    log_path: Path,
) -> subprocess.Popen[bytes]:
    """Запускает процесс отсоединённо (своя сессия), вывод — в *log_path*."""
    snapshot.runtime_log_dir.mkdir(parents=True, exist_ok=True)
    with log_path.open("ab") as log_handle:
        process = subprocess.Popen(
            command,
            cwd=str(snapshot.repo_root),
            env=screen_check.child_environment(snapshot),
            stdin=subprocess.DEVNULL,
            stdout=log_handle,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
    return process


def sync_module_files(snapshot: Snapshot) -> list[str]:
    """Атомарно синхронизирует файлы модуля дашборда из source в install."""
    source_dir = snapshot.module_source_dir
    install_dir = snapshot.module_install_dir
    for required in ("app.py", "module.json"):
        if not (source_dir / required).is_file():
            raise ScreenError(f"нет исходника модуля {source_dir / required}")
    install_dir.mkdir(parents=True, exist_ok=True)
    changed: list[str] = []
    for name in ("app.py", "module.json", "__init__.py"):
        source_path = source_dir / name
        if source_path.is_file():
            content = source_path.read_bytes()
        elif name == "__init__.py":
            content = b""
        else:
            continue
        destination = install_dir / name
        if destination.is_file() and destination.read_bytes() == content:
            continue
        staging_path = install_dir / f".{name}.staging-{os.getpid()}"
        try:
            staging_path.write_bytes(content)
            os.replace(staging_path, destination)
        finally:
            if staging_path.exists():
                staging_path.unlink()
        changed.append(name)
    return changed


def _run_trcc_checked(
    snapshot: Snapshot,
    cli_args: list[str],
    description: str,
    timeout: float,
) -> subprocess.CompletedProcess[str]:
    try:
        result = screen_check.run_trcc(snapshot, cli_args, timeout=timeout)
    except (OSError, subprocess.SubprocessError) as exc:
        raise ScreenError(f"{description}: trcc не выполнился: {exc}") from exc
    if result.returncode != 0:
        output = (result.stdout.strip() + " " + result.stderr.strip()).strip()
        raise ScreenError(f"{description}: trcc rc={result.returncode}: {output}")
    return result


def _app_section(config: dict[str, Any] | None) -> dict[str, Any]:
    if not isinstance(config, dict):
        return {}
    app_section = config.get("app")
    return app_section if isinstance(app_section, dict) else {}


def _module_installs(app_section: dict[str, Any]) -> dict[str, Any]:
    installs = app_section.get("module_installs")
    return installs if isinstance(installs, dict) else {}


def _module_flags(app_section: dict[str, Any]) -> dict[str, Any]:
    modules = app_section.get("modules")
    return modules if isinstance(modules, dict) else {}


def _wait_trcc_config(
    snapshot: Snapshot,
    predicate,
    description: str,
) -> dict[str, Any]:
    deadline = time.monotonic() + CONFIG_UPDATE_TIMEOUT_S
    while time.monotonic() < deadline:
        config = screen_check.read_json(snapshot.trcc_json_path)
        if config is not None and predicate(config):
            return config
        time.sleep(CONFIG_POLL_INTERVAL_S)
    raise ScreenError(
        f"конфиг {snapshot.trcc_json_path} не подтвердил {description} "
        f"за {CONFIG_UPDATE_TIMEOUT_S:.0f} с"
    )


def ensure_module_enabled(snapshot: Snapshot) -> None:
    """Идемпотентно включает модуль dashboard в trcc (developer + install + on)."""
    config = screen_check.read_json(snapshot.trcc_json_path)
    app_section = _app_section(config)
    if app_section.get("developer_mode") is not True:
        _run_trcc_checked(
            snapshot,
            ["system", "modules", "developer", "on"],
            "включение developer_mode",
            MODULE_CLI_TIMEOUT_S,
        )
        config = _wait_trcc_config(
            snapshot,
            lambda item: _app_section(item).get("developer_mode") is True,
            "developer_mode=true",
        )
        app_section = _app_section(config)

    if not isinstance(_module_installs(app_section).get("dashboard"), dict):
        _run_trcc_checked(
            snapshot,
            [
                "system",
                "modules",
                "install-folder",
                str(snapshot.module_source_dir),
                "--yes",
            ],
            "установка модуля dashboard из папки",
            MODULE_INSTALL_TIMEOUT_S,
        )
        config = _wait_trcc_config(
            snapshot,
            lambda item: isinstance(
                _module_installs(_app_section(item)).get("dashboard"),
                dict,
            ),
            "запись установки module_installs.dashboard",
        )
        app_section = _app_section(config)

    if _module_flags(app_section).get("dashboard") is not True:
        _run_trcc_checked(
            snapshot,
            ["system", "modules", "on", "dashboard"],
            "включение модуля dashboard",
            MODULE_CLI_TIMEOUT_S,
        )
        _wait_trcc_config(
            snapshot,
            lambda item: _module_flags(_app_section(item)).get("dashboard") is True,
            "app.modules.dashboard=true",
        )
    log_step("модуль dashboard установлен и включён в trcc")


def stop_processes(pids: list[int], description: str) -> None:
    """Останавливает перечисленные PID с диагностикой при неудаче."""
    failures: list[int] = []
    for pid in pids:
        log_step(f"останавливаю {description} pid={pid}")
        if not screen_check.stop_process(pid):
            failures.append(pid)
    if failures:
        raise ScreenError(f"не удалось остановить {description}: pids={failures}")


def _overlay_logs_healthy(snapshot: Snapshot, pid: int) -> bool:
    since = screen_check.daemon_start_timestamp(pid)
    report = screen_check.analyze_overlay_logs(
        snapshot.trcc_logs_dir,
        snapshot.device_key,
        since=since,
    )
    return report.healthy


def _start_daemon(snapshot: Snapshot) -> int:
    log_path = snapshot.runtime_log_dir / "daemon.log"
    python_path = snapshot.trcc_venv / "bin" / "python"
    if not python_path.exists():
        raise ScreenError(f"нет python в trcc-окружении: {python_path}")
    log_step("запускаю наш trcc daemon со снимковым env")
    process = start_detached(
        [str(python_path), "-m", "trcc", "daemon"],
        snapshot,
        log_path,
    )
    deadline = time.monotonic() + DAEMON_START_TIMEOUT_S
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise ScreenError(
                f"trcc daemon завершился rc={process.returncode}; лог: {log_tail(log_path)}"
            )
        owner = screen_check.find_socket_owner(snapshot.trcc_socket_path)
        if owner == process.pid:
            log_step(f"наш trcc daemon запущен pid={process.pid}, владеет сокетом")
            return int(process.pid)
        time.sleep(DAEMON_POLL_INTERVAL_S)
    raise ScreenError(
        f"trcc daemon pid={process.pid} не занял сокет {snapshot.trcc_socket_path} "
        f"за {DAEMON_START_TIMEOUT_S:.0f} с; лог: {log_tail(log_path)}"
    )


def reconcile_daemon(snapshot: Snapshot, *, module_changed: bool) -> int:
    """Оставляет только наш демон: переиспользует подходящий или запускает новый."""
    daemons = screen_check.find_daemon_processes()
    socket_owner = screen_check.find_socket_owner(snapshot.trcc_socket_path)
    keeper: int | None = None
    if not module_changed:
        for pid in daemons:
            if pid != socket_owner:
                continue
            issues = screen_check.daemon_env_issues(pid, snapshot, require_state_exists=True)
            if issues:
                log_step(f"trcc daemon pid={pid} не наш по env: {'; '.join(issues)}")
                continue
            if _overlay_logs_healthy(snapshot, pid):
                keeper = pid
            else:
                log_step(
                    f"trcc daemon pid={pid} подходит по env, но лог оверлея устарел/вымылся — "
                    "перезапущу наш демон для свежего доказательства"
                )
            break
    others = [pid for pid in daemons if pid != keeper]
    for pid in others:
        issues = screen_check.daemon_env_issues(pid, snapshot, require_state_exists=False)
        description = (
            "trcc daemon с чужим env"
            if issues
            else "наш trcc daemon (перезапуск для свежего кода/лога)"
        )
        stop_processes([pid], description)
    if keeper is not None:
        current_owner = screen_check.find_socket_owner(snapshot.trcc_socket_path)
        if current_owner == keeper:
            log_step(f"переиспользую наш trcc daemon pid={keeper}")
            return keeper
        stop_processes([keeper], "наш trcc daemon без сокета")

    remaining = screen_check.find_daemon_processes()
    if remaining:
        stop_processes(remaining, "trcc daemon с устаревшим/чужим env")

    deadline = time.monotonic() + SOCKET_RELEASE_TIMEOUT_S
    while time.monotonic() < deadline:
        owner = screen_check.find_socket_owner(snapshot.trcc_socket_path)
        if owner is None:
            break
        time.sleep(SOCKET_POLL_INTERVAL_S)
    else:
        owner = screen_check.find_socket_owner(snapshot.trcc_socket_path)
        if owner is not None:
            raise ScreenError(
                f"сокет {snapshot.trcc_socket_path} всё ещё занят pid={owner} "
                "после остановки демонов"
            )

    socket_path = snapshot.trcc_socket_path
    if socket_path.exists() and screen_check.find_socket_owner(socket_path) is None:
        try:
            socket_path.unlink()
            log_step(f"удалён устаревший файл сокета {socket_path}")
        except OSError as exc:
            raise ScreenError(f"не удалось удалить устаревший сокет {socket_path}: {exc}") from exc
    return _start_daemon(snapshot)


def _manager_stale_reason(snapshot: Snapshot, pids: list[int]) -> str | None:
    if not pids:
        return None
    if len(pids) > 1:
        return f"запущено несколько менеджеров: pids={pids}"
    pid = pids[0]
    issues = screen_check.daemon_env_issues(pid, snapshot, require_state_exists=False)
    if issues:
        return f"env процесса не совпадает со снимком: {'; '.join(issues)}"
    manager_files = [snapshot.manager_config]
    manager_source = snapshot.repo_root / "src" / "manager"
    if manager_source.is_dir():
        manager_files.extend(manager_source.glob("*.py"))
    try:
        newest_mtime = max(
            path.stat().st_mtime for path in manager_files if path.exists()
        )
        started_at = psutil.Process(pid).create_time()
    except (OSError, psutil.Error):
        return None
    if newest_mtime > started_at:
        return "конфиг/код менеджера новее запущенного процесса"
    return None


def ensure_manager(snapshot: Snapshot) -> None:
    """Поднимает/перезапускает менеджер и применяет mode снимка через /theme."""
    health = screen_check.http_get_json(snapshot.manager_health_url, timeout=HEALTH_HTTP_TIMEOUT_S)
    pids = screen_check.find_stack_processes(snapshot, "manager")
    reuse = False
    if health is not None and health.get("status") == "ok":
        stale_reason = _manager_stale_reason(snapshot, pids)
        if stale_reason is None:
            reuse = True
            pid_text = str(pids[0]) if pids else "внешний"
            log_step(f"переиспользую менеджер (pid={pid_text}, health ok)")
        else:
            log_step(f"перезапускаю менеджер: {stale_reason}")
    else:
        log_step("менеджер не отвечает на health — запускаю")
    if not reuse:
        if pids:
            stop_processes(pids, "наш hardwarescreen-manager")
        manager_bin = snapshot.app_venv / "bin" / "hardwarescreen-manager"
        if not manager_bin.exists():
            raise ScreenError(f"нет менеджера в окружении: {manager_bin}")
        log_path = snapshot.runtime_log_dir / "manager.log"
        process = start_detached(
            [str(manager_bin), "--config", str(snapshot.manager_config)],
            snapshot,
            log_path,
        )
        deadline = time.monotonic() + MANAGER_START_TIMEOUT_S
        started = False
        while time.monotonic() < deadline:
            if process.poll() is not None:
                raise ScreenError(
                    f"менеджер завершился rc={process.returncode}; лог: {log_tail(log_path)}"
                )
            payload = screen_check.http_get_json(
                snapshot.manager_health_url,
                timeout=HEALTH_HTTP_TIMEOUT_S,
            )
            if payload is not None and payload.get("status") == "ok":
                log_step(f"менеджер запущен pid={process.pid}, health ok")
                started = True
                break
            time.sleep(MANAGER_POLL_INTERVAL_S)
        if not started:
            raise ScreenError(
                f"менеджер не ответил на health за {MANAGER_START_TIMEOUT_S:.0f} с; "
                f"лог: {log_tail(log_path)}"
            )
    if snapshot.manager_mode:
        theme_url = f"{snapshot.manager_url}/theme"
        try:
            response = screen_check.post_json(
                theme_url,
                {"mode": snapshot.manager_mode},
                timeout=MANAGER_POST_TIMEOUT_S,
            )
        except Exception as exc:
            raise ScreenError(f"POST {theme_url} не удался: {exc}") from exc
        if response.get("mode") != snapshot.manager_mode:
            raise ScreenError(
                f"менеджер не применил mode={snapshot.manager_mode}: ответ {response!r}"
            )
        log_step(
            f"менеджер: mode={snapshot.manager_mode}, "
            f"active_theme={response.get('active_theme')}"
        )


def _current_bridge_seq(snapshot: Snapshot) -> int | None:
    health = screen_check.http_get_json(
        snapshot.manager_health_url,
        timeout=HEALTH_HTTP_TIMEOUT_S,
    )
    if health is not None:
        seq = health.get("seq")
        if isinstance(seq, int) and not isinstance(seq, bool):
            return seq
    state = screen_check.read_state(snapshot)
    if state is not None:
        seq = state.get("seq")
        if isinstance(seq, int) and not isinstance(seq, bool):
            return seq
    return None


def ensure_stubdata(snapshot: Snapshot) -> None:
    """Поднимает stubdata при необходимости и ждёт рост seq моста."""
    pids = screen_check.find_stack_processes(snapshot, "stubdata")
    launched: subprocess.Popen[bytes] | None = None
    log_path = snapshot.runtime_log_dir / "stubdata.log"
    if pids:
        stale = False
        try:
            config_mtime = snapshot.stubdata_config.stat().st_mtime
            if config_mtime > psutil.Process(pids[0]).create_time():
                stale = True
        except (OSError, psutil.Error):
            stale = False
        if stale:
            log_step("конфиг stubdata новее процесса — перезапускаю stubdata")
            stop_processes(pids, "наш hardwarescreen-stubdata")
            pids = []
    if pids:
        log_step(f"переиспользую stubdata pid={pids[0]}")
    else:
        stubdata_bin = snapshot.app_venv / "bin" / "hardwarescreen-stubdata"
        if not stubdata_bin.exists():
            raise ScreenError(f"нет stubdata в окружении: {stubdata_bin}")
        log_step("запускаю stubdata")
        launched = start_detached(
            [str(stubdata_bin), "--config", str(snapshot.stubdata_config)],
            snapshot,
            log_path,
        )
        log_step(f"stubdata запущен pid={launched.pid}")
    baseline_seq = _current_bridge_seq(snapshot)
    deadline = time.monotonic() + STUBDATA_SEQ_TIMEOUT_S
    while time.monotonic() < deadline:
        if launched is not None and launched.poll() is not None:
            raise ScreenError(
                f"stubdata завершился rc={launched.returncode}; лог: {log_tail(log_path)}"
            )
        current_seq = _current_bridge_seq(snapshot)
        if (
            baseline_seq is not None
            and current_seq is not None
            and current_seq > baseline_seq
        ):
            log_step(f"stubdata работает: seq {baseline_seq} -> {current_seq}")
            return
        if baseline_seq is None and current_seq is not None and current_seq > 0:
            log_step(f"мост заполнен: seq={current_seq}")
            return
        time.sleep(SEQ_POLL_INTERVAL_S)
    raise ScreenError(
        f"seq моста не вырос за {STUBDATA_SEQ_TIMEOUT_S:.0f} с "
        f"(было {baseline_seq}, сейчас {_current_bridge_seq(snapshot)})"
    )


def apply_theme(snapshot: Snapshot) -> None:
    """Идемпотентно применяет тему снимка через ``trcc theme cloud-load``."""
    result = _run_trcc_checked(
        snapshot,
        ["theme", "cloud-load", snapshot.device_key, snapshot.theme],
        f"применение темы {snapshot.theme}",
        THEME_LOAD_TIMEOUT_S,
    )
    first_line = result.stdout.strip().splitlines()[:1]
    log_step(
        f"тема {snapshot.theme} применена: {first_line[0] if first_line else 'ok'}"
    )
    deadline = time.monotonic() + THEME_CONFIRM_TIMEOUT_S
    background_path = ""
    while time.monotonic() < deadline:
        config = screen_check.read_json(snapshot.trcc_json_path) or {}
        devices = config.get("devices")
        devices = devices if isinstance(devices, dict) else {}
        device = devices.get(snapshot.device_key)
        device = device if isinstance(device, dict) else {}
        background_path = str(device.get("background_path") or "")
        if background_path.endswith(f"{snapshot.theme}.mp4"):
            log_step(f"trcc.json: background_path={background_path}")
            return
        time.sleep(THEME_CONFIRM_POLL_S)
    raise ScreenError(
        f"после cloud-load фон в trcc.json не заканчивается на "
        f"{snapshot.theme}.mp4 (последний={background_path!r})"
    )


def sync_theme_markers(snapshot: Snapshot) -> None:
    """Синхронизирует маркеры текущей темы приложения настроек со снимком."""
    if snapshot.theme_db_path.exists():
        try:
            screen_check.upsert_current_theme(
                snapshot.theme_db_path,
                snapshot.theme,
                snapshot.brightness,
            )
        except (sqlite3.Error, OSError) as exc:
            raise ScreenError(
                f"не удалось синхронизировать {snapshot.theme_db_path}: {exc}"
            ) from exc
        log_step(
            f"маркер themes.db: current_theme tid={snapshot.theme} "
            f"brightness={snapshot.brightness} video_path=NULL"
        )
    else:
        log_step(f"{snapshot.theme_db_path} отсутствует — маркер БД не трогаю")

    review_state_path = snapshot.review_state_path
    if not review_state_path.exists():
        log_step(f"{review_state_path} отсутствует — состояние конфигуратора не трогаю")
        return
    desired = json.dumps({"last": snapshot.theme}, indent=2)
    try:
        existing = review_state_path.read_text(encoding="utf-8")
    except OSError:
        existing = ""
    if existing == desired:
        log_step(f"review_state.json уже указывает на {snapshot.theme}")
        return
    staging_path = review_state_path.with_name(
        f".{review_state_path.name}.staging-{os.getpid()}"
    )
    try:
        with staging_path.open("w", encoding="utf-8") as handle:
            handle.write(desired)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(staging_path, review_state_path)
    finally:
        if staging_path.exists():
            staging_path.unlink()
    log_step(f"review_state.json -> last={snapshot.theme}")


def ensure_preview(snapshot: Snapshot) -> None:
    """Запускает конфигуратор темы, если включён в снимке, и проверяет, что жив."""
    if not snapshot.preview_enabled:
        log_step("конфигуратор выключен в снимке")
        return
    script = snapshot.preview_script
    if not script.is_file():
        raise ScreenError(f"скрипт конфигуратора не найден: {script}")
    pids = screen_check.find_stack_processes(snapshot, "preview")
    if pids:
        log_step(f"переиспользую конфигуратор pid={pids[0]}")
        return
    python_path = snapshot.trcc_venv / "bin" / "python"
    if not python_path.exists():
        raise ScreenError(f"нет python в trcc-окружении: {python_path}")
    log_path = snapshot.runtime_log_dir / "preview.log"
    log_step("запускаю конфигуратор темы")
    process = start_detached([str(python_path), str(script)], snapshot, log_path)
    deadline = time.monotonic() + PREVIEW_ALIVE_WAIT_S
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise ScreenError(
                f"конфигуратор завершился rc={process.returncode}; лог: {log_tail(log_path)}"
            )
        time.sleep(PREVIEW_ALIVE_POLL_S)
    log_step(f"конфигуратор запущен pid={process.pid}")


def wait_overlay_evidence(snapshot: Snapshot, daemon_pid: int) -> None:
    """Ждёт в свежем логе демона подтверждение показанного оверлея."""
    since = screen_check.daemon_start_timestamp(daemon_pid)
    deadline = time.monotonic() + OVERLAY_LOG_TIMEOUT_S
    report = screen_check.analyze_overlay_logs(
        snapshot.trcc_logs_dir,
        snapshot.device_key,
        since=since,
        tail_bytes=LOG_WAIT_TAIL_BYTES,
    )
    while time.monotonic() < deadline:
        report = screen_check.analyze_overlay_logs(
            snapshot.trcc_logs_dir,
            snapshot.device_key,
            since=since,
            tail_bytes=LOG_WAIT_TAIL_BYTES,
        )
        if report.healthy:
            log_step(
                f"лог подтверждает оверлей: dashboard enabled, последний show "
                f"{report.last_show_ts}, overlay.end после нет"
            )
            return
        time.sleep(OVERLAY_LOG_POLL_S)
    raise ScreenError(
        f"за {OVERLAY_LOG_TIMEOUT_S:.0f} с в логе нет подтверждения оверлея: "
        f"dashboard_enabled={report.enabled}, show_count={report.show_count}, "
        f"ended_after_show={report.ended_after_show}, "
        f"последний show={report.last_show_ts}, последний end={report.last_end_ts}"
    )


def run_up(snapshot: Snapshot) -> int:
    """Поднимает стек по снимку и выполняет verify."""
    log_step(
        f"снимок: device={snapshot.device_key}, theme={snapshot.theme}, "
        f"brightness={snapshot.brightness}, mode={snapshot.manager_mode}"
    )
    changed_files = sync_module_files(snapshot)
    if changed_files:
        log_step(f"модуль дашборда синхронизирован: {', '.join(changed_files)}")
    else:
        log_step("модуль дашборда уже совпадает с исходниками")
    daemon_pid = reconcile_daemon(snapshot, module_changed=bool(changed_files))
    ensure_module_enabled(snapshot)
    ensure_manager(snapshot)
    ensure_stubdata(snapshot)
    apply_theme(snapshot)
    sync_theme_markers(snapshot)
    ensure_preview(snapshot)
    wait_overlay_evidence(snapshot, daemon_pid)
    return 0 if screen_check.run_verification(snapshot) else 1


def run_down(snapshot: Snapshot) -> int:
    """Останавливает конфигуратор, stubdata, менеджер и наш демон."""
    failed = False
    for kind, label in (
        ("preview", "конфигуратор"),
        ("stubdata", "stubdata"),
        ("manager", "менеджер"),
    ):
        pids = screen_check.find_stack_processes(snapshot, kind)
        if not pids:
            log_step(f"{label}: не запущен")
            continue
        for pid in pids:
            log_step(f"останавливаю {label} pid={pid}")
            if not screen_check.stop_process(pid):
                log_fail(f"не удалось остановить {label} pid={pid}")
                failed = True

    daemons = screen_check.find_daemon_processes()
    our_pids: list[int] = []
    foreign_pids: list[int] = []
    for pid in daemons:
        issues = screen_check.daemon_env_issues(pid, snapshot, require_state_exists=False)
        if issues:
            foreign_pids.append(pid)
        else:
            our_pids.append(pid)
    if foreign_pids:
        log_step(f"не трогаю чужие trcc daemon: pids={foreign_pids}")
    if not our_pids:
        log_step("наш trcc daemon не запущен")
    for pid in our_pids:
        log_step(f"останавливаю наш trcc daemon pid={pid}")
        if not screen_check.stop_process(pid):
            log_fail(f"не удалось остановить наш trcc daemon pid={pid}")
            failed = True
    log_step("стек тестового экрана остановлен" if not failed else "стек остановлен с ошибками")
    return 1 if failed else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="test_screen.py",
        description="Тестовый экран: поднять (up), проверить (verify), остановить (down).",
    )
    parser.add_argument(
        "action",
        nargs="?",
        choices=("up", "verify", "down"),
        default="up",
        help="действие (по умолчанию up)",
    )
    parser.add_argument(
        "--snapshot",
        default=None,
        help="путь к YAML-снимку (по умолчанию test_screen.yaml в корне репозитория)",
    )
    arguments = parser.parse_args(argv)
    try:
        snapshot = load_snapshot(Path(arguments.snapshot) if arguments.snapshot else None)
        if arguments.action == "up":
            return run_up(snapshot)
        if arguments.action == "verify":
            return 0 if screen_check.run_verification(snapshot) else 1
        return run_down(snapshot)
    except (ScreenError, ValueError) as exc:
        log_fail(str(exc))
        return 1


# --- Константы ---
DAEMON_START_TIMEOUT_S = 25.0
DAEMON_POLL_INTERVAL_S = 0.4
SOCKET_RELEASE_TIMEOUT_S = 8.0
SOCKET_POLL_INTERVAL_S = 0.3
MODULE_CLI_TIMEOUT_S = 20.0
MODULE_INSTALL_TIMEOUT_S = 30.0
CONFIG_UPDATE_TIMEOUT_S = 10.0
CONFIG_POLL_INTERVAL_S = 0.3
MANAGER_START_TIMEOUT_S = 20.0
MANAGER_POLL_INTERVAL_S = 0.4
MANAGER_POST_TIMEOUT_S = 10.0
HEALTH_HTTP_TIMEOUT_S = 2.0
STUBDATA_SEQ_TIMEOUT_S = 15.0
SEQ_POLL_INTERVAL_S = 0.5
THEME_LOAD_TIMEOUT_S = 60.0
THEME_CONFIRM_TIMEOUT_S = 10.0
THEME_CONFIRM_POLL_S = 0.4
PREVIEW_ALIVE_WAIT_S = 1.5
PREVIEW_ALIVE_POLL_S = 0.3
OVERLAY_LOG_TIMEOUT_S = 25.0
OVERLAY_LOG_POLL_S = 0.6
LOG_WAIT_TAIL_BYTES = 1_000_000
LOG_TAIL_READ_BYTES = 4096
LOG_TAIL_MAX_LINES = 12


if __name__ == "__main__":
    raise SystemExit(main())
