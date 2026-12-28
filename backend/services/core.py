"""共享基础：领域常量、ApiError、通用 helper（日期/数值/规范化）与共享事务上下文管理器 `transaction`。"""
from __future__ import annotations

import contextlib
import json
import os
import random
import re
import sqlite3
import uuid
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from ..config import (
    AI_DEFAULT_BASE_URL,
    AI_DEFAULT_MAX_TOKENS,
    AI_DEFAULT_MODEL,
    AI_DEFAULT_TEMPERATURE,
    APP_NAME,
    APP_VERSION,
    DB_PATH,
)
from ..db import connect, json_dumps, json_loads, now_ts, today_str

# ---------------------------------------------------------------------------
# 领域常量（re-export 自 backend.services）
# ---------------------------------------------------------------------------
OBJECTIVE_TYPES = {"single", "multiple", "judge", "fill"}

REVIEW_INTERVALS = [1, 3, 7, 14, 30]

MODE_LABELS = {
    "practice": "章节练习", "daily": "日测", "weekly": "周测", "mock": "摸底测试",
    "past_exam": "真题精选", "review": "错题复习", "wrong": "错题练习", "custom": "自选题库", "auto": "自动测试",
}

TASK_TYPE_LABELS = {
    "study": "学习", "practice": "练习", "quiz": "测验", "review": "复习", "exam": "模拟", "summary": "总结",
    "knowledge": "知识学习", "test": "日常测试", "deliverable": "交付物",
}

TASK_STATUSES = {"pending", "completed", "skipped"}

PLAN_STATUSES = {"active", "completed", "archived"}

MASTERY_STATUSES = {"not_started", "learning", "mastered"}

TASK_RULE_KINDS = {"notes", "test", "combo", "wrong", "manual"}

TASK_AUTO_KINDS = {"notes", "test", "combo", "wrong"}

PHASE_STATUS_LABELS = {
    "pending": "未开始", "active": "进行中", "overdue": "已逾期", "completed": "已完成",
}

DEFAULT_PHASE_CRITERIA = {"min_task_pct": 100, "min_avg_score": 60}

AI_RETRIEVAL_MODES = {"auto", "tools", "off"}

AI_THINKING_MODES = {"auto", "on", "off"}


TRANSACTION_SAVEPOINT_PREFIX = "_svc_tx_sp_"
_TRANSACTION_STATE: dict[int, dict[str, Any]] = {}


@contextlib.contextmanager
def transaction(conn: sqlite3.Connection, immediate: bool = False):
    """共享写事务上下文管理器（支持嵌套）。

    用法::

        with transaction(conn):
            conn.execute(...)
            conn.execute(...)

    语义：
    - 最外层：若连接尚未处于事务中则执行 ``BEGIN``（``immediate=True`` 时执行
      ``BEGIN IMMEDIATE``，用于计划同步等需要提前获取写锁的串行化场景）；正常退出自动 ``COMMIT``，
      抛出异常（含 BaseException）自动 ``ROLLBACK`` 并原样重抛。
    - 嵌套层：使用 ``SAVEPOINT`` / ``RELEASE SAVEPOINT``；内层异常时回滚到保存点并重抛，
      由外层决定整体提交或回滚。若连接已处于外部事务（例如调用方自行 BEGIN），
      也以保存点方式加入并在成功时只释放保存点，不擅自提交外部事务。
    """
    conn_id = id(conn)
    state = _TRANSACTION_STATE.get(conn_id)
    if state is not None:
        depth = state["depth"] + 1
        sp = f"{TRANSACTION_SAVEPOINT_PREFIX}{depth}"
        conn.execute(f"SAVEPOINT {sp}")
        state["depth"] = depth
        try:
            yield conn
        except BaseException:
            state["depth"] = depth - 1
            try:
                conn.execute(f"ROLLBACK TO SAVEPOINT {sp}")
                conn.execute(f"RELEASE SAVEPOINT {sp}")
            except Exception:
                pass
            raise
        else:
            state["depth"] = depth - 1
            conn.execute(f"RELEASE SAVEPOINT {sp}")
            return

    outer = not conn.in_transaction
    depth = 1
    state = {"depth": depth, "outer": outer, "savepoint": None}
    _TRANSACTION_STATE[conn_id] = state
    if outer:
        conn.execute("BEGIN IMMEDIATE" if immediate else "BEGIN")
    else:
        sp = f"{TRANSACTION_SAVEPOINT_PREFIX}{depth}"
        conn.execute(f"SAVEPOINT {sp}")
        state["savepoint"] = sp
    try:
        yield conn
    except BaseException:
        _TRANSACTION_STATE.pop(conn_id, None)
        try:
            if outer:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
            elif state.get("savepoint"):
                conn.execute(f"ROLLBACK TO SAVEPOINT {state['savepoint']}")
                conn.execute(f"RELEASE SAVEPOINT {state['savepoint']}")
        except Exception:
            pass
        raise
    else:
        _TRANSACTION_STATE.pop(conn_id, None)
        if outer:
            if conn.in_transaction:
                conn.commit()
        elif state.get("savepoint"):
            conn.execute(f"RELEASE SAVEPOINT {state['savepoint']}")
class ApiError(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.message = message
        self.status = status


def _conn() -> sqlite3.Connection:
    return connect()


def _now_dt() -> datetime:
    return datetime.now().astimezone()


def _today() -> str:
    return date.today().isoformat()


def _parse_date(value: str) -> date | None:
    try:
        return date.fromisoformat(str(value)[:10])
    except (TypeError, ValueError):
        return None


def _safe_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _ans_list(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        return [str(x).strip() for x in value if str(x).strip() != ""]
    s = str(value).strip()
    return [s] if s else []


def _norm_text(value: str) -> str:
    return " ".join(str(value).strip().lower().split())


def _norm_judge(value: str) -> str:
    v = _norm_text(value)
    if v in {"true", "t", "1", "对", "正确", "√", "yes", "是"}:
        return "true"
    if v in {"false", "f", "0", "错", "错误", "×", "no", "否"}:
        return "false"
    return v


def _normalize_options(options: Any) -> list[dict[str, str]]:
    if isinstance(options, dict):
        return [{"key": str(k).upper(), "text": str(v)} for k, v in options.items()]
    out: list[dict[str, str]] = []
    if isinstance(options, list):
        for i, item in enumerate(options):
            if isinstance(item, dict):
                out.append({"key": str(item.get("key") or chr(65 + i)).upper(), "text": str(item.get("text", ""))})
            else:
                out.append({"key": chr(65 + i), "text": str(item)})
    return sorted(out, key=lambda o: o["key"])


def _answer_json(answer: Any) -> str:
    return json_dumps({"answers": _ans_list(answer)})


def _clamp_float(value: Any, low: float, high: float, default: float) -> float:
    try:
        num = float(value)
    except (TypeError, ValueError):
        num = default
    return max(low, min(high, num))


__all__ = [
    'transaction',
    'OBJECTIVE_TYPES',
    'REVIEW_INTERVALS',
    'MODE_LABELS',
    'TASK_TYPE_LABELS',
    'TASK_STATUSES',
    'PLAN_STATUSES',
    'MASTERY_STATUSES',
    'TASK_RULE_KINDS',
    'TASK_AUTO_KINDS',
    'PHASE_STATUS_LABELS',
    'DEFAULT_PHASE_CRITERIA',
    'AI_RETRIEVAL_MODES',
    'AI_THINKING_MODES',
    'ApiError',
    '_conn',
    '_now_dt',
    '_today',
    '_parse_date',
    '_safe_int',
    '_ans_list',
    '_norm_text',
    '_norm_judge',
    '_normalize_options',
    '_answer_json',
    '_clamp_float',
]
