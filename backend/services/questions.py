"""题库与套卷（questions / papers）。"""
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

from .core import ApiError, _ans_list, _answer_json, _norm_judge, _normalize_options, _safe_int, transaction


def _question_dict(row: sqlite3.Row, include_explain: bool = True) -> dict[str, Any]:
    d = dict(row)
    options = json_loads(d.pop("options_json", "[]"), [])
    answer_obj = json_loads(d.pop("answer_json", "{}"), {})
    answer = answer_obj.get("answers", []) if isinstance(answer_obj, dict) else _ans_list(answer_obj)
    d["options"] = options
    d["answer"] = answer
    d["tags"] = json_loads(d.pop("tags_json", "[]"), [])
    if not include_explain:
        d["explanation"] = ""
    d["user_modified"] = bool(d.get("user_modified"))
    d["active"] = bool(d.get("active", 1))
    d["attempt_count"] = int(d.get("attempt_count") or 0)
    d["correct_count"] = int(d.get("correct_count") or 0)
    d["in_wrong_book"] = bool(d.get("in_wrong_book", 0))
    d["chapter_name"] = d.get("chapter_name") or "未分类"
    for key in ("question_type", "source_type"):
        d.setdefault(key, "")
    return d


def _get_question_row(conn: sqlite3.Connection, qid: int) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT q.*, c.name AS chapter_name, "
        "(SELECT COUNT(*) FROM attempts a WHERE a.question_id=q.id) AS attempt_count, "
        "(SELECT COUNT(*) FROM attempts a WHERE a.question_id=q.id AND a.is_correct=1) AS correct_count, "
        "EXISTS(SELECT 1 FROM wrong_book w WHERE w.question_id=q.id AND w.status!='mastered') AS in_wrong_book "
        "FROM questions q LEFT JOIN chapters c ON c.id=q.chapter_id WHERE q.id=?",
        (qid,),
    ).fetchone()


def list_questions(conn: sqlite3.Connection, params: dict[str, Any]) -> dict[str, Any]:
    page = max(1, _safe_int(params.get("page"), 1))
    page_size = min(100, max(1, _safe_int(params.get("page_size"), 20)))
    where = ["q.active=1"]
    args: list[Any] = []
    if params.get("chapter_id"):
        where.append("q.chapter_id=?")
        args.append(_safe_int(params.get("chapter_id")))
    if params.get("question_type"):
        where.append("q.question_type=?")
        args.append(params["question_type"])
    if params.get("source_type"):
        where.append("q.source_type=?")
        args.append(params["source_type"])
    if params.get("search"):
        kw = f"%{str(params['search']).strip()}%"
        where.append("(q.stem LIKE ? OR q.explanation LIKE ? OR q.source_name LIKE ? OR q.tags_json LIKE ?)")
        args.extend([kw, kw, kw, kw])
    if str(params.get("in_wrong", "")) in {"1", "true", "yes"}:
        where.append("EXISTS(SELECT 1 FROM wrong_book w WHERE w.question_id=q.id AND w.status!='mastered')")
    if str(params.get("unseen", "")) in {"1", "true"}:
        where.append("NOT EXISTS(SELECT 1 FROM attempts a WHERE a.question_id=q.id)")
    sql_where = " AND ".join(where)
    total = conn.execute(f"SELECT COUNT(*) c FROM questions q WHERE {sql_where}", args).fetchone()["c"]
    rows = conn.execute(
        "SELECT q.*, c.name AS chapter_name, "
        "(SELECT COUNT(*) FROM attempts a WHERE a.question_id=q.id) AS attempt_count, "
        "(SELECT COUNT(*) FROM attempts a WHERE a.question_id=q.id AND a.is_correct=1) AS correct_count, "
        "EXISTS(SELECT 1 FROM wrong_book w WHERE w.question_id=q.id AND w.status!='mastered') AS in_wrong_book "
        f"FROM questions q LEFT JOIN chapters c ON c.id=q.chapter_id WHERE {sql_where} "
        "ORDER BY q.chapter_id IS NULL, q.chapter_id, q.source_path, q.source_order, q.id LIMIT ? OFFSET ?",
        args + [page_size, (page - 1) * page_size],
    ).fetchall()
    return {"items": [_question_dict(r) for r in rows], "total": total, "page": page, "page_size": page_size}


def get_question(conn: sqlite3.Connection, qid: int) -> dict[str, Any]:
    row = _get_question_row(conn, qid)
    if not row or not row["active"]:
        raise ApiError("题目不存在", 404)
    return _question_dict(row)


def create_question(conn: sqlite3.Connection, data: dict[str, Any]) -> dict[str, Any]:
    from .plans import mark_plan_dirty  # lazy import: 避免跨域循环导入
    qtype = str(data.get("question_type") or "single")
    if qtype not in {"single", "multiple", "judge", "fill", "short"}:
        raise ApiError("不支持的题型")
    stem = str(data.get("stem") or "").strip()
    if not stem:
        raise ApiError("题干不能为空")
    options = _normalize_options(data.get("options") or [])
    if qtype == "judge" and not options:
        options = [{"key": "T", "text": "正确"}, {"key": "F", "text": "错误"}]
    if qtype in {"single", "multiple"} and len(options) < 2:
        raise ApiError("选择题至少需要 2 个选项")
    answer = _ans_list(data.get("answer"))
    if qtype in {"single", "multiple", "judge"} and not answer:
        raise ApiError("请提供答案")
    if qtype == "single":
        answer = [answer[0].upper()]
    if qtype == "multiple":
        answer = sorted({a.upper() for a in answer})
    if qtype == "judge":
        answer = [_norm_judge(answer[0])]
    uid = str(data.get("uid") or f"q-user:{uuid.uuid4().hex[:12]}")
    ts = now_ts()
    with transaction(conn):
        cur = conn.execute(
            "INSERT INTO questions(uid,chapter_id,question_type,stem,options_json,answer_json,explanation,difficulty,importance,"
            "source_type,source_name,source_path,source_order,tags_json,score,active,user_modified,created_at,updated_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                uid, _safe_int(data.get("chapter_id")) or None, qtype, stem, json_dumps(options), _answer_json(answer),
                str(data.get("explanation") or ""), _safe_int(data.get("difficulty"), 2),
                str(data.get("importance") or "normal"), str(data.get("source_type") or "user"),
                str(data.get("source_name") or "我的题库"), str(data.get("source_path") or "user"), 0,
                json_dumps(data.get("tags") or ["自建"]), float(data.get("score") or 1), 1, 1, ts, ts,
            ),
        )
        mark_plan_dirty(conn)
    return get_question(conn, cur.lastrowid)


def update_question(conn: sqlite3.Connection, qid: int, data: dict[str, Any]) -> dict[str, Any]:
    from .plans import mark_plan_dirty  # lazy import: 避免跨域循环导入
    row = _get_question_row(conn, qid)
    if not row:
        raise ApiError("题目不存在", 404)
    fields: dict[str, Any] = {}
    if "stem" in data:
        if not str(data["stem"]).strip():
            raise ApiError("题干不能为空")
        fields["stem"] = str(data["stem"]).strip()
    if "question_type" in data:
        if data["question_type"] not in {"single", "multiple", "judge", "fill", "short"}:
            raise ApiError("不支持的题型")
        fields["question_type"] = data["question_type"]
    if "options" in data:
        fields["options_json"] = json_dumps(_normalize_options(data["options"]))
    if "answer" in data:
        ans = _ans_list(data["answer"])
        qtype = data.get("question_type", row["question_type"])
        if qtype in {"single", "multiple", "judge"} and not ans:
            raise ApiError("请提供答案")
        if qtype == "single":
            ans = [ans[0].upper()]
        if qtype == "multiple":
            ans = sorted({a.upper() for a in ans})
        if qtype == "judge":
            ans = [_norm_judge(ans[0])]
        fields["answer_json"] = _answer_json(ans)
    for key in ("explanation", "importance", "source_name"):
        if key in data:
            fields[key] = str(data[key] or "")
    if "chapter_id" in data:
        fields["chapter_id"] = _safe_int(data["chapter_id"]) or None
    if "difficulty" in data:
        fields["difficulty"] = _safe_int(data["difficulty"], 2)
    if "score" in data:
        fields["score"] = float(data["score"])
    if "tags" in data:
        fields["tags_json"] = json_dumps(data["tags"] or [])
    if "active" in data:
        fields["active"] = 1 if data["active"] else 0
    if not fields:
        return get_question(conn, qid)
    fields["user_modified"] = 1
    fields["updated_at"] = now_ts()
    sets = ", ".join(f"{k}=?" for k in fields)
    with transaction(conn):
        conn.execute(f"UPDATE questions SET {sets} WHERE id=?", list(fields.values()) + [qid])
        mark_plan_dirty(conn)
    return get_question(conn, qid)


def delete_question(conn: sqlite3.Connection, qid: int, permanent: bool = False) -> dict[str, Any]:
    from .plans import mark_plan_dirty  # lazy import: 避免跨域循环导入
    row = _get_question_row(conn, qid)
    if not row:
        raise ApiError("题目不存在", 404)
    with transaction(conn):
        if permanent and not row["attempt_count"] and not row["in_wrong_book"]:
            conn.execute("DELETE FROM questions WHERE id=?", (qid,))
        else:
            conn.execute("UPDATE questions SET active=0,user_modified=1,updated_at=? WHERE id=?", (now_ts(), qid))
        mark_plan_dirty(conn)
    return {"ok": True}


def _paper_total_score(conn: sqlite3.Connection, paper_id: int) -> float:
    row = conn.execute(
        "SELECT COALESCE(SUM(q.score),0) s FROM paper_questions pq JOIN questions q ON q.id=pq.question_id WHERE pq.paper_id=?",
        (paper_id,),
    ).fetchone()
    return float(row["s"] or 0)


def list_papers(conn: sqlite3.Connection, params: dict[str, Any]) -> dict[str, Any]:
    where = ["1=1"]
    args: list[Any] = []
    if params.get("paper_type"):
        where.append("p.paper_type=?")
        args.append(params["paper_type"])
    if params.get("chapter_id"):
        where.append("p.chapter_id=?")
        args.append(_safe_int(params.get("chapter_id")))
    rows = conn.execute(
        f"SELECT p.*, c.name AS chapter_name FROM papers p LEFT JOIN chapters c ON c.id=p.chapter_id WHERE {' AND '.join(where)} ORDER BY p.paper_type, p.source_path",
        args,
    ).fetchall()
    items = []
    for r in rows:
        d = dict(r)
        d["chapter_name"] = d.get("chapter_name") or "综合"
        d["question_count"] = conn.execute("SELECT COUNT(*) c FROM paper_questions WHERE paper_id=?", (d["id"],)).fetchone()["c"]
        d["total_score"] = _paper_total_score(conn, d["id"])
        sessions = conn.execute(
            "SELECT id,status,earned_score,total_score,objective_correct,objective_count,started_at,completed_at,time_spent_seconds "
            "FROM quiz_sessions WHERE paper_id=? ORDER BY id DESC", (d["id"],)
        ).fetchall()
        completed = [dict(s) for s in sessions if s["status"] == "completed"]
        d["attempt_count"] = len(sessions)
        d["completed_count"] = len(completed)
        if completed:
            last = completed[0]
            d["last_session_id"] = last["id"]
            d["last_score"] = last["earned_score"]
            d["last_total"] = last["total_score"]
            d["last_accuracy"] = round(last["objective_correct"] * 100 / last["objective_count"], 1) if last["objective_count"] else None
            d["best_score"] = max(s["earned_score"] for s in completed)
        else:
            d["last_session_id"] = None
            d["last_score"] = None
            d["last_total"] = d["total_score"]
            d["last_accuracy"] = None
            d["best_score"] = None
        in_progress = [dict(s) for s in sessions if s["status"] == "in_progress"]
        d["in_progress_session_id"] = in_progress[0]["id"] if in_progress else None
        items.append(d)
    return {"items": items, "total": len(items)}


def get_paper(conn: sqlite3.Connection, paper_id: int) -> dict[str, Any]:
    row = conn.execute(
        "SELECT p.*, c.name AS chapter_name FROM papers p LEFT JOIN chapters c ON c.id=p.chapter_id WHERE p.id=?", (paper_id,)
    ).fetchone()
    if not row:
        raise ApiError("套卷不存在", 404)
    d = dict(row)
    d["chapter_name"] = d.get("chapter_name") or "综合"
    qrows = conn.execute(
        "SELECT q.*, c.name AS chapter_name FROM paper_questions pq JOIN questions q ON q.id=pq.question_id "
        "LEFT JOIN chapters c ON c.id=q.chapter_id WHERE pq.paper_id=? AND q.active=1 ORDER BY pq.position", (paper_id,)
    ).fetchall()
    d["questions"] = [_question_dict(r) for r in qrows]
    d["question_count"] = len(d["questions"])
    d["total_score"] = sum(q["score"] for q in d["questions"])
    return d


__all__ = [
    '_question_dict',
    '_get_question_row',
    'list_questions',
    'get_question',
    'create_question',
    'update_question',
    'delete_question',
    '_paper_total_score',
    'list_papers',
    'get_paper',
]
