"""错题本（wrongbook）。"""
from __future__ import annotations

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

from .core import ApiError, _parse_date, _safe_int, _today, transaction


def _wrong_due_day(params: dict[str, Any] | None = None) -> str:
    """错题复习按自然日到期：默认今天，也支持按任务/接口指定日期。"""
    raw = ""
    if params:
        raw = str(params.get("date") or params.get("due_date") or params.get("as_of") or "").strip()
    if not raw:
        return _today()
    parsed = _parse_date(raw)
    if not parsed:
        raise ApiError("日期格式应为 YYYY-MM-DD")
    return parsed.isoformat()


def _due_wrong_count(conn: sqlite3.Connection, day: str | None = None) -> int:
    day = day or _today()
    return conn.execute(
        "SELECT COUNT(*) c FROM wrong_book WHERE status!='mastered' "
        "AND (next_review_at IS NULL OR next_review_at='' OR substr(next_review_at,1,10)<=?)",
        (day,),
    ).fetchone()["c"]


def list_wrong_book(conn: sqlite3.Connection, params: dict[str, Any]) -> dict[str, Any]:
    due_day = _wrong_due_day(params)
    where = ["1=1"]
    args: list[Any] = []
    if params.get("status"):
        where.append("w.status=?")
        args.append(params["status"])
    if params.get("chapter_id"):
        where.append("q.chapter_id=?")
        args.append(_safe_int(params.get("chapter_id")))
    rows = conn.execute(
        "SELECT w.*, q.stem,q.question_type,q.options_json,q.answer_json,q.explanation,q.source_name,q.chapter_id,"
        "c.name AS chapter_name FROM wrong_book w JOIN questions q ON q.id=w.question_id "
        f"LEFT JOIN chapters c ON c.id=q.chapter_id WHERE {' AND '.join(where)} ORDER BY w.next_review_at IS NULL, w.next_review_at, w.updated_at DESC",
        args,
    ).fetchall()
    due_only = str(params.get("due_only", "")) in {"1", "true"}
    items = []
    for r in rows:
        d = dict(r)
        options = json_loads(d.pop("options_json"), [])
        answer = json_loads(d.pop("answer_json"), {}).get("answers", [])
        d["question"] = {
            "id": d.pop("question_id"), "stem": d.pop("stem"), "question_type": d.pop("question_type"), "options": options,
            "answer": answer, "explanation": d.pop("explanation", ""), "source_name": d.pop("source_name", ""),
            "chapter_id": d.get("chapter_id"), "chapter_name": d.pop("chapter_name", "未分类"),
        }
        next_review_at = str(d.get("next_review_at") or "")
        d["due"] = d["status"] != "mastered" and (not next_review_at or next_review_at[:10] <= due_day)
        if due_only and not d["due"]:
            continue
        items.append(d)
    pending = sum(1 for i in items if i["status"] != "mastered")
    due = sum(1 for i in items if i["due"])
    mastered = sum(1 for i in items if i["status"] == "mastered")
    return {
        "items": items, "total": len(items), "pending": pending, "due": due, "mastered": mastered,
        "due_date": due_day,
    }


def get_due_wrong_set(conn: sqlite3.Connection, params: dict[str, Any] | None = None) -> dict[str, Any]:
    """返回指定自然日（默认今天）之前所有到期待回炉的错题集合。"""
    params = params if isinstance(params, dict) else {}
    result = list_wrong_book(conn, {**params, "due_only": "1"})
    result["date"] = result.get("due_date") or _wrong_due_day(params)
    result["count"] = result.get("total", 0)
    return result


def get_wrong_book_stats(conn: sqlite3.Connection, params: dict[str, Any] | None = None) -> dict[str, Any]:
    total = conn.execute("SELECT COUNT(*) c FROM wrong_book").fetchone()["c"]
    due_day = _wrong_due_day(params)
    due = _due_wrong_count(conn, due_day)
    mastered = conn.execute("SELECT COUNT(*) c FROM wrong_book WHERE status='mastered'").fetchone()["c"]
    pending = conn.execute("SELECT COUNT(*) c FROM wrong_book WHERE status!='mastered'").fetchone()["c"]
    return {"total": total, "pending": pending, "due": due, "mastered": mastered, "due_date": due_day}


def add_wrong_book(conn: sqlite3.Connection, data: dict[str, Any]) -> dict[str, Any]:
    from .plans import mark_plan_dirty, sync_plan_progress  # lazy import: 避免跨域循环导入
    from .sessions import _review_due  # lazy import: 避免跨域循环导入
    qid = _safe_int(data.get("question_id"))
    q = conn.execute("SELECT id FROM questions WHERE id=?", (qid,)).fetchone()
    if not q:
        raise ApiError("题目不存在", 404)
    ts = now_ts()
    existing = conn.execute("SELECT * FROM wrong_book WHERE question_id=?", (qid,)).fetchone()
    with transaction(conn):
        if existing:
            conn.execute(
                "UPDATE wrong_book SET reason=COALESCE(?,reason),note=COALESCE(?,note),status='pending',mastered_at=NULL,"
                "next_review_at=COALESCE(next_review_at,?),updated_at=? WHERE question_id=?",
                (data.get("reason"), data.get("note"), _review_due(), ts, qid),
            )
        else:
            conn.execute(
                "INSERT INTO wrong_book(question_id,reason,note,status,stage,review_count,correct_streak,added_at,updated_at,next_review_at,source) "
                "VALUES(?,?,?,?,0,0,0,?,?,?,?)",
                (qid, str(data.get("reason") or "手动加入"), str(data.get("note") or ""), "pending", ts, ts, _review_due(), "manual"),
            )
        mark_plan_dirty(conn)
    sync_plan_progress(conn)
    return {"ok": True}


def update_wrong_book(conn: sqlite3.Connection, qid: int, data: dict[str, Any]) -> dict[str, Any]:
    from .plans import mark_plan_dirty, sync_plan_progress  # lazy import: 避免跨域循环导入
    existing = conn.execute("SELECT * FROM wrong_book WHERE question_id=?", (qid,)).fetchone()
    if not existing:
        raise ApiError("错题记录不存在", 404)
    ts = now_ts()
    fields: dict[str, Any] = {}
    for key in ("reason", "note"):
        if key in data:
            fields[key] = str(data[key] or "")
    if data.get("status") == "mastered":
        fields.update({"status": "mastered", "mastered_at": ts, "next_review_at": None})
    elif data.get("status") == "pending":
        fields.update({"status": "pending", "mastered_at": None})
    if data.get("reset"):
        fields.update({"stage": 0, "correct_streak": 0, "status": "pending", "mastered_at": None, "next_review_at": ts})
    if fields:
        fields["updated_at"] = ts
        sets = ", ".join(f"{k}=?" for k in fields)
        with transaction(conn):
            conn.execute(f"UPDATE wrong_book SET {sets} WHERE question_id=?", list(fields.values()) + [qid])
            mark_plan_dirty(conn)
        sync_plan_progress(conn)
    return {"ok": True}


def delete_wrong_book(conn: sqlite3.Connection, qid: int) -> dict[str, Any]:
    from .plans import mark_plan_dirty, sync_plan_progress  # lazy import: 避免跨域循环导入
    with transaction(conn):
        conn.execute("DELETE FROM wrong_book WHERE question_id=?", (qid,))
        mark_plan_dirty(conn)
    sync_plan_progress(conn)
    return {"ok": True}


def remove_correct_wrong_book(conn: sqlite3.Connection, data: dict[str, Any]) -> dict[str, Any]:
    """把指定答题会话中答对且仍在错题本里的题目批量移出错题本。"""
    from .plans import mark_plan_dirty, sync_plan_progress  # lazy import: 避免跨域循环导入
    from .sessions import _session_row  # lazy import: 避免跨域循环导入
    sid = _safe_int(data.get("session_id"))
    if not sid:
        raise ApiError("缺少 session_id")
    session = _session_row(conn, sid)
    if not session:
        raise ApiError("答题记录不存在", 404)
    rows = conn.execute(
        "SELECT DISTINCT a.question_id FROM attempts a "
        "JOIN session_questions sq ON sq.session_id=a.session_id AND sq.question_id=a.question_id "
        "JOIN wrong_book w ON w.question_id=a.question_id "
        "WHERE a.session_id=? AND a.is_correct=1",
        (sid,),
    ).fetchall()
    qids = sorted({int(r["question_id"]) for r in rows})
    if qids:
        marks = ",".join("?" for _ in qids)
        with transaction(conn):
            conn.execute(f"DELETE FROM wrong_book WHERE question_id IN ({marks})", qids)
            mark_plan_dirty(conn)
        sync_plan_progress(conn)
    return {"ok": True, "removed": len(qids), "removed_question_ids": qids}


__all__ = [
    '_wrong_due_day',
    '_due_wrong_count',
    'list_wrong_book',
    'get_due_wrong_set',
    'get_wrong_book_stats',
    'add_wrong_book',
    'update_wrong_book',
    'delete_wrong_book',
    'remove_correct_wrong_book',
]
