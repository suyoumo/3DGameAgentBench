"""Run the mining gate directly from a source checkout."""
from pathlib import Path
import sys

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from mining_module.cli import main

    raise SystemExit(main())
