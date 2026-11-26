"""共享 fixtures 与工具：让所有测试能 import kiosk 包。

测试运行方式（任意路径）：
    python -m unittest discover -s tests -v
或
    PYTHONPATH=src python -m unittest discover -s tests -v
"""
from __future__ import annotations

import os
import sys

# 把 src/ 加进 sys.path，这样测试既能从仓库根直接 `python -m unittest`，
# 也能从任意目录跑。优先用绝对路径避免和可能的已安装包混淆。
_HERE = os.path.dirname(os.path.abspath(__file__))
_REPO = os.path.dirname(_HERE)
_SRC = os.path.join(_REPO, "src")
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)
