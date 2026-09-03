@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"

echo 正在准备造题器依赖...
uv sync --frozen --no-dev
if errorlevel 1 (
    echo 依赖准备失败，请确认已经安装 uv。
    pause
    exit /b 1
)
uv run --frozen --no-dev playwright install chromium
if errorlevel 1 (
    echo Chromium 准备失败，请查看上方错误信息。
    pause
    exit /b 1
)

echo 正在启动造题器：http://127.0.0.1:8400/
uv run --frozen --no-dev arena-authoring
if errorlevel 1 (
    echo 造题器启动失败，请查看上方错误信息。
    pause
    exit /b 1
)
