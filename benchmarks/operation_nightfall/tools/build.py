#!/usr/bin/env python3
"""Build the Operation Nightfall benchmark artifact from benchmark-local source.

This file is intentionally scaffold-only for now. The migrated package will follow the
same authoring model as benchmarks/aether_sanctum: editable source in src/, built artifact
in reference/index.html, and benchmark-local verification/golden files.
"""
from __future__ import annotations

from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / 'src'
OUT = ROOT / 'reference' / 'index.html'


def main() -> int:
    if not any(SRC.iterdir()):
        sys.stderr.write('[build] operation_nightfall scaffold has no src files yet\n')
        return 2
    sys.stderr.write('[build] operation_nightfall build pipeline not implemented yet\n')
    return 2


if __name__ == '__main__':
    raise SystemExit(main())
