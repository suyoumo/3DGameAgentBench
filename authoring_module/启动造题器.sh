#!/bin/sh
set -eu

SCRIPT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
cd "$SCRIPT_DIR"

printf '%s\n' '正在准备造题器依赖...'
uv sync --frozen --no-dev
uv run --frozen --no-dev playwright install chromium

printf '%s\n' '正在启动造题器：http://127.0.0.1:8400/'
exec uv run --frozen --no-dev arena-authoring
