#!/usr/bin/env bash
# Установка с нуля на чистый компьютер: клонирует дашборд с сабмодулями и trcc
# (ветка с оверлеем и JPEG 4:4:4 уже в ней), создаёт .venv и .venv-trcc и поднимает тестовый экран.
#
# Использование:
#   deploy/fresh_install.sh [целевая папка]
# По умолчанию целевая папка — "fresh install" в корне репозитория (путь с пробелом,
# поэтому все пути везде в кавычках).
#
# Нужно: интернет, git, Python 3.14+ (с модулем venv), ffmpeg.
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
TARGET="${1:-$REPO_ROOT/fresh install}"

DASHBOARD_URL="https://github.com/AlexShutov/ThermalrightDisplayInfoScreen.git"
TRCC_URL="https://github.com/AlexShutov/thermalright-trcc-linux.git"
TRCC_BRANCH="module-overlay-on-top-of-theme"
JPEG_FIX_BRANCH="jpeg-444-no-chroma-subsampling"
JPEG_FIX_COMMIT="2243c5fa4555f268b5c09ad8635a562bcfe96ceb"

log() {
    printf '== %s\n' "$*"
}

die() {
    printf 'ОШИБКА: %s\n' "$*" >&2
    exit 1
}

# --- Проверка инструментов ---
command -v git >/dev/null 2>&1 || die "не найден git — установите git и повторите"

PYTHON_BIN="${PYTHON_BIN:-}"
if [ -z "$PYTHON_BIN" ]; then
    if command -v python3.14 >/dev/null 2>&1; then
        PYTHON_BIN="$(command -v python3.14)"
    elif command -v python3 >/dev/null 2>&1; then
        PYTHON_BIN="$(command -v python3)"
    else
        die "не найден python3.14/python3 — нужен Python 3.14+ с модулем venv"
    fi
fi
if ! "$PYTHON_BIN" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 14) else 1)'; then
    die "нужен Python 3.14+ (найден $PYTHON_BIN: $("$PYTHON_BIN" --version 2>&1))"
fi

if ! command -v ffmpeg >/dev/null 2>&1 && [ ! -x "/opt/homebrew/bin/ffmpeg" ]; then
    die "не найден ffmpeg — установите ffmpeg (нужен trcc для видео тем)"
fi

# --- Целевой каталог (идемпотентно) ---
mkdir -p "$TARGET" || die "не удалось создать целевую папку: $TARGET"
TARGET="$(cd "$TARGET" && pwd)"
DASHBOARD_CLONE="$TARGET/hardwarescreen"
TRCC_CLONE="$TARGET/trcc"

log "целевая папка: $TARGET"
log "python: $PYTHON_BIN ($("$PYTHON_BIN" --version 2>&1))"

# --- Клон дашборда с сабмодулями ---
if [ -d "$DASHBOARD_CLONE/.git" ]; then
    log "клон дашборда уже есть — обновляю сабмодули"
    git -C "$DASHBOARD_CLONE" submodule update --init --recursive \
        || die "не удалось обновить сабмодули в $DASHBOARD_CLONE"
elif [ -e "$DASHBOARD_CLONE" ]; then
    die "$DASHBOARD_CLONE существует, но это не git-клон — уберите его или укажите другой каталог"
else
    log "клонирую дашборд с сабмодулями: $DASHBOARD_URL"
    git clone --recurse-submodules "$DASHBOARD_URL" "$DASHBOARD_CLONE" \
        || die "не удалось клонировать дашборд из $DASHBOARD_URL (нужен интернет?)"
fi

# --- Клон trcc и ветка с оверлеем поверх темы ---
if [ -d "$TRCC_CLONE/.git" ]; then
    log "клон trcc уже есть — обновляю ветку $TRCC_BRANCH"
    git -C "$TRCC_CLONE" fetch origin "$TRCC_BRANCH" \
        || die "не удалось получить ветку $TRCC_BRANCH из $TRCC_URL"
else
    if [ -e "$TRCC_CLONE" ]; then
        die "$TRCC_CLONE существует, но это не git-клон"
    fi
    log "клонирую trcc: $TRCC_URL"
    git clone "$TRCC_URL" "$TRCC_CLONE" \
        || die "не удалось клонировать trcc из $TRCC_URL (нужен интернет?)"
    git -C "$TRCC_CLONE" fetch origin "$TRCC_BRANCH" \
        || die "не удалось получить ветку $TRCC_BRANCH из $TRCC_URL"
fi
if git -C "$TRCC_CLONE" rev-parse --verify --quiet "refs/heads/$TRCC_BRANCH" >/dev/null; then
    git -C "$TRCC_CLONE" checkout "$TRCC_BRANCH" \
        || die "не удалось перейти на ветку $TRCC_BRANCH в $TRCC_CLONE"
else
    git -C "$TRCC_CLONE" checkout -b "$TRCC_BRANCH" "origin/$TRCC_BRANCH" \
        || die "не удалось создать ветку $TRCC_BRANCH из origin/$TRCC_BRANCH"
fi

# --- JPEG 4:4:4: после мержа апстрима фикс уже в ветке (TurboJPEG + Pillow-фолбэк),
# поэтому cherry-pick старого коммита нужен только для клона старой ветки ---
if git -C "$TRCC_CLONE" show "HEAD:src/trcc/adapters/render/qt.py" 2>/dev/null \
        | grep -q "_pillow_jpeg"; then
    log "JPEG 4:4:4 уже в ветке $TRCC_BRANCH — cherry-pick не нужен"
else
    if ! git -C "$TRCC_CLONE" cat-file -e "${JPEG_FIX_COMMIT}^{commit}" 2>/dev/null; then
        git -C "$TRCC_CLONE" fetch origin "$JPEG_FIX_BRANCH" \
            || die "не удалось получить коммит JPEG-фикса $JPEG_FIX_COMMIT"
    fi
    if git -C "$TRCC_CLONE" merge-base --is-ancestor "$JPEG_FIX_COMMIT" HEAD 2>/dev/null; then
        log "JPEG 4:4:4 фикс уже в истории ветки ($JPEG_FIX_COMMIT) — пропускаю cherry-pick"
    elif git -C "$TRCC_CLONE" show "$JPEG_FIX_COMMIT" --pretty=format: \
            | git -C "$TRCC_CLONE" apply --reverse --check - >/dev/null 2>&1; then
        log "JPEG 4:4:4 фикс уже применён в рабочем дереве — пропускаю cherry-pick"
    else
        log "применяю JPEG 4:4:4 фикс $JPEG_FIX_COMMIT cherry-pick"
        if ! git -C "$TRCC_CLONE" -c commit.gpgsign=false cherry-pick "$JPEG_FIX_COMMIT"; then
            git -C "$TRCC_CLONE" cherry-pick --abort >/dev/null 2>&1 || true
            die "не удалось применить JPEG 4:4:4 фикс $JPEG_FIX_COMMIT (конфликт cherry-pick)"
        fi
    fi
fi

# --- Окружение приложения .venv ---
ensure_venv() {
    local venv_dir="$1"
    if [ ! -x "$venv_dir/bin/python" ]; then
        log "создаю окружение $venv_dir"
        "$PYTHON_BIN" -m venv "$venv_dir" \
            || die "не удалось создать venv $venv_dir"
    fi
}

APP_VENV="$DASHBOARD_CLONE/.venv"
TRCC_VENV="$DASHBOARD_CLONE/.venv-trcc"
ensure_venv "$APP_VENV"
if [ -f "$APP_VENV/.fresh_installed" ]; then
    log ".venv уже установлен — пропускаю pip install"
else
    log "устанавливаю пакет hardwarescreen в .venv (editable)"
    "$APP_VENV/bin/python" -m pip install -e "$DASHBOARD_CLONE" \
        || die "не удалось выполнить pip install -e в $APP_VENV"
    : > "$APP_VENV/.fresh_installed"
fi

# --- Окружение trcc .venv-trcc (daemon импортирует модуль дашборда из него) ---
ensure_venv "$TRCC_VENV"
if [ -f "$TRCC_VENV/.fresh_installed" ]; then
    log ".venv-trcc уже установлен — пропускаю pip install"
else
    log "устанавливаю trcc, dashboard и DashboardWidgets в .venv-trcc (editable)"
    "$TRCC_VENV/bin/python" -m pip install -e "$TRCC_CLONE" \
        || die "не удалось установить trcc в $TRCC_VENV"
    "$TRCC_VENV/bin/python" -m pip install -e "$DASHBOARD_CLONE" \
        || die "не удалось установить dashboard в $TRCC_VENV"
    "$TRCC_VENV/bin/python" -m pip install -e "$DASHBOARD_CLONE/DashboardWidgets" \
        || die "не удалось установить DashboardWidgets в $TRCC_VENV"
    : > "$TRCC_VENV/.fresh_installed"
fi

# --- Поднять тестовый экран (синхронизирует модуль в trcc-user и грузит тему e054) ---
log "поднимаю тестовый экран: .venv/bin/python tools/test_screen.py up"
(
    cd "$DASHBOARD_CLONE"
    "$APP_VENV/bin/python" tools/test_screen.py up
) || die "test_screen.py up завершился с ошибкой — смотрите вывод выше"

log "готово: тестовый экран поднят (клон: $DASHBOARD_CLONE)"
