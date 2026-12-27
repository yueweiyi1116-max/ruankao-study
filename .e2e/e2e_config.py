"""端到端 Python 测试共享配置（纯标准库，可被 `.e2e/test-*.py` 直接 import）。

所有路径 / 地址都允许用环境变量覆盖：
  STUDY_ROOT            仓库根目录
  STUDY_BASE_URL        被测服务地址
  STUDY_DB_PATH         隔离测试数据库（pytest 注入临时 fixture 库）
  STUDY_FIXTURES_PATH   fixtures bundle 路径
"""
from __future__ import annotations

import os
import shutil
from pathlib import Path

DEFAULT_ROOT = Path(__file__).resolve().parent.parent
ROOT = Path(os.environ.get("STUDY_ROOT") or DEFAULT_ROOT).resolve()
BASE = (os.environ.get("STUDY_BASE_URL") or "http://127.0.0.1:8765").rstrip("/")
DB_PATH = Path(os.environ.get("STUDY_DB_PATH") or (DEFAULT_ROOT / "data" / "study.db")).resolve()
FIXTURES_PATH = Path(
    os.environ.get("STUDY_FIXTURES_PATH")
    or (DEFAULT_ROOT / "fixtures" / "demo_bundle.json")
).resolve()


def isolated_db_copy(directory: str | os.PathLike[str], name: str = "study.db") -> Path:
    """把当前测试数据库复制到指定临时目录，返回副本路径（只读源库，绝不改生产库）。"""
    if not DB_PATH.is_file():
        raise FileNotFoundError(
            f"测试数据库不存在：{DB_PATH}（请通过 STUDY_DB_PATH 指定隔离的 fixture 数据库）"
        )
    target_dir = Path(directory)
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / name
    shutil.copy2(DB_PATH, target)
    return target
