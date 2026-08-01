"""tests/ 的公共路径引导：让 `import probe_longhorizon.change_spec` 在仓库根可用。

probe_longhorizon 没有 __init__.py，靠 PEP 420 命名空间包导入，前提是仓库根在 sys.path。
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
