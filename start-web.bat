@echo off
rem Windows: double-click to open the ScriptMate web workflow.
rem The first run creates .venv and installs ScriptMate; later runs reuse it.
chcp 65001 >nul
setlocal
cd /d "%~dp0"

set "PY="
where py >nul 2>nul && set "PY=py -3"
if not defined PY (
  where python >nul 2>nul && set "PY=python"
)

if not exist ".venv\Scripts\scriptmate.exe" (
  if not defined PY goto nopython
  echo 正在准备运行环境（首次需要一两分钟）……
  %PY% -m venv .venv || goto nopython
  ".venv\Scripts\python.exe" -m pip install --quiet --upgrade pip
  ".venv\Scripts\python.exe" -m pip install --quiet -e . || goto failed
)

where ffmpeg >nul 2>nul || echo 提示：未找到 ffmpeg，视频只能看封面。安装 ffmpeg 后可按多帧核对视频画面。
".venv\Scripts\scriptmate.exe" web --config config.toml --output-root scriptmate-web-output %*
goto end

:nopython
echo 需要 Python 3.9 或更高版本：https://www.python.org/downloads/
echo 安装时请勾选 "Add python.exe to PATH"，然后重新双击本文件。
goto end

:failed
echo 安装失败，请检查网络后重试；仍失败时请把上面的报错发给维护者。

:end
pause
