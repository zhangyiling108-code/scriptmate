#!/usr/bin/env bash
# Start the ScriptMate web workflow. The first run creates .venv and installs ScriptMate;
# later runs reuse it and reinstall only when pyproject.toml changes.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
VENV_DIR="${VENV_DIR:-.venv}"
MARKER="$VENV_DIR/.scriptmate-installed"

find_python() {
  for candidate in "${PYTHON_BIN:-}" python3.12 python3.11 python3.10 python3 python; do
    if [ -n "$candidate" ] && command -v "$candidate" >/dev/null 2>&1 \
      && "$candidate" -c 'import sys; raise SystemExit(sys.version_info < (3, 9))' 2>/dev/null; then
      echo "$candidate"
      return 0
    fi
  done
  return 1
}

if [ ! -x "$VENV_DIR/bin/scriptmate" ] || [ ! -f "$MARKER" ] || [ pyproject.toml -nt "$MARKER" ]; then
  if ! PYTHON="$(find_python)"; then
    echo "需要 Python 3.9 或更高版本：https://www.python.org/downloads/" >&2
    exit 1
  fi
  echo "正在准备运行环境（首次需要一两分钟）……"
  [ -d "$VENV_DIR" ] || "$PYTHON" -m venv "$VENV_DIR"
  "$VENV_DIR/bin/python" -m pip install --quiet --upgrade pip
  "$VENV_DIR/bin/python" -m pip install --quiet -e .
  touch "$MARKER"
fi

if ! command -v ffmpeg >/dev/null 2>&1; then
  echo "提示：未找到 ffmpeg，视频只能看封面。安装 ffmpeg 后可按多帧核对视频画面。"
fi

exec "$VENV_DIR/bin/scriptmate" web --config config.toml --output-root scriptmate-web-output "$@"
