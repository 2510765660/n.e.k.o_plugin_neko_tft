"""pytest 的路径准备。

市场校验会直接在插件目录下跑 pytest；`tests/fixtures.py` 是平级模块
（不是包），所以要把 tests 目录和插件根目录都加进 sys.path。
"""

import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
_TESTS = Path(__file__).resolve().parent

for _p in (str(_ROOT), str(_ROOT.parent), str(_TESTS)):
    if _p not in sys.path:
        sys.path.insert(0, _p)
