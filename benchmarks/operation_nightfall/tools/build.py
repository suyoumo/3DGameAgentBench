#!/usr/bin/env python3
"""Build the Operation Nightfall benchmark artifact from benchmark-local source.

Same authoring model as benchmarks/apex_circuit: editable source in src/ (game modules plus a
local engine/ subtree), runnable package in reference/, and per-checkpoint golden packages
generated from the same source with a checkpoint flag injected into main.js.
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
    'world.js',
    'zone.js',
    'bots.js',
    'weapons.js',
    'hud.js',
}

CHECKPOINTS = 4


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
    inject = f"globalThis.__nightfallCheckpoint = {checkpoint};\n"
    if inject not in text:
        text = inject + text
    path.write_text(text, encoding='utf-8')


def main() -> int:
    if not SRC.exists() or not (SRC / 'index.html').exists() or not (SRC / 'main.js').exists():
        sys.stderr.write('[build] src/ is missing or incomplete\n')
        return 2
    if not (SRC / 'engine').exists():
        sys.stderr.write('[build] src/engine/ is missing\n')
        return 2

    _copy_runtime(REF)

    for checkpoint in range(1, CHECKPOINTS + 1):
        cp_dir = GOLDEN / f'cp{checkpoint}_pkg'
        _copy_runtime(cp_dir)
        _write_checkpoint_main(cp_dir, checkpoint)
        shell = (SRC / 'index.html').read_text(encoding='utf-8')
        shell = shell.replace('./main.js', f'./cp{checkpoint}_pkg/main.js')
        shell += '\n<!-- oracle checkpoint package -->\n<!-- __arena_state -->\n'
        (GOLDEN / f'cp{checkpoint}_index.html').write_text(shell, encoding='utf-8')

    print('[build] copied operation_nightfall source package into reference/')
    print(f'[build] refreshed golden checkpoint packages cp1..cp{CHECKPOINTS} from current source')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
