#!/bin/sh
set -eu
ROOT=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
cd "$ROOT"

PYTHON=${PYTHON:-python3}
if [ ! -x .venv/bin/python ]; then
    "$PYTHON" -m venv .venv
    .venv/bin/python -m ensurepip --upgrade
    .venv/bin/python -m pip install --upgrade pip
    .venv/bin/python -m pip install -e .
elif ! .venv/bin/python -c 'import annotator_app, uvicorn' >/dev/null 2>&1; then
    if ! .venv/bin/python -m pip --version >/dev/null 2>&1; then
        .venv/bin/python -m ensurepip --upgrade
    fi
    .venv/bin/python -m pip install -e .
fi

export ANNOTATOR_SERVER_PORT="${ANNOTATOR_SERVER_PORT:-${ARENA_SERVER_PORT:-8400}}"
export ANNOTATOR_PREVIEW_PORT="${ANNOTATOR_PREVIEW_PORT:-${ARENA_PREVIEW_PORT:-8401}}"
( sleep 2; .venv/bin/python -m webbrowser "http://127.0.0.1:${ANNOTATOR_SERVER_PORT}/" >/dev/null 2>&1 || true ) &
exec .venv/bin/python -m uvicorn annotator_app.main:app --host 127.0.0.1 --port "$ANNOTATOR_SERVER_PORT"
