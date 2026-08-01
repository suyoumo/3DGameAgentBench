#!/usr/bin/env python3
"""Build the Apex Circuit benchmark artifact from benchmark-local source.

This migrated package keeps editable benchmark-local source under src/ and copies the
runnable files to reference/. It intentionally remains simple for the first migration pass:
Apex is still authored as ES modules plus a local engine subtree, and the reference artifact
is a self-contained package directory rather than a single concatenated HTML file.

The build also refreshes golden checkpoint packages from the current benchmark-local source so
checkpoint oracles can evolve turn-by-turn while staying runnable as standalone HTML files.
"""
from __future__ import annotations

from pathlib import Path
import shutil
import sys

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / 'src'
REF = ROOT / 'reference'
ASSETS = ROOT / 'assets'
GOLDEN = ROOT / 'golden'

KEEP = {
    'index.html',
    'main.js',
    'track.js',
    'rivals.js',
    'hud.js',
}


def _copy_tree(src: Path, dst: Path) -> None:
    if dst.exists():
        shutil.rmtree(dst)
    shutil.copytree(src, dst)


def _copy_runtime(dst: Path) -> None:
    dst.mkdir(parents=True, exist_ok=True)
    for name in KEEP:
        path = SRC / name
        if path.exists():
            shutil.copy2(path, dst / name)
    _copy_tree(SRC / 'engine', dst / 'engine')
    if ASSETS.exists():
        _copy_tree(ASSETS, dst / 'assets')


def _write_checkpoint_main(dst: Path, checkpoint: int) -> None:
    path = dst / 'main.js'
    text = path.read_text(encoding='utf-8')
    inject = f"globalThis.__apexCheckpoint = {checkpoint};\n"
    marker = "import {\n"
    if inject not in text:
        text = inject + text
    path.write_text(text, encoding='utf-8')


def main() -> int:
    if not SRC.exists():
        sys.stderr.write('[build] missing src/ directory\n')
        return 2
    if not (SRC / 'index.html').exists() or not (SRC / 'main.js').exists():
        sys.stderr.write('[build] src/index.html or src/main.js is missing\n')
        return 2
    if not (SRC / 'engine').exists():
        sys.stderr.write('[build] src/engine/ is missing\n')
        return 2

    _copy_runtime(REF)

    for checkpoint in range(1, 5):
        cp_dir = GOLDEN / f'cp{checkpoint}_pkg'
        _copy_runtime(cp_dir)
        _write_checkpoint_main(cp_dir, checkpoint)
        html = GOLDEN / f'cp{checkpoint}_index.html'
        shell = (SRC / 'index.html').read_text(encoding='utf-8')
        shell = shell.replace('./main.js', f'./cp{checkpoint}_pkg/main.js')
        shell += '\n<!-- oracle checkpoint package -->\n<!-- __arena_state -->\n'
        html.write_text(shell, encoding='utf-8')

    print('[build] copied apex_circuit source package into reference/')
    print('[build] refreshed golden checkpoint packages cp1..cp4 from current source')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
