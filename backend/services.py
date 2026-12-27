"""业务逻辑：题库、答题、错题复习、知识点、计划、统计与备份。"""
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

from .config import (
    AI_DEFAULT_BASE_URL,
    AI_DEFAULT_MAX_TOKENS,
    AI_DEFAULT_MODEL,
    AI_DEFAULT_TEMPERATURE,
    APP_NAME,
    APP_VERSION,
    DB_PATH,
)
from .db import connect, json_dumps, json_loads, now_ts, today_str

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


# ---------- 章节 ----------

def list_chapters(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    chapters = [dict(r) for r in conn.execute("SELECT * FROM chapters ORDER BY sort_order, id")]
    for ch in chapters:
        cid = ch["id"]
        ch["notes_completed"] = bool(ch.get("notes_completed"))
        ch["notes_completed_at"] = ch.get("notes_completed_at")
        ch["question_count"] = conn.execute(
            "SELECT COUNT(*) c FROM questions WHERE active=1 AND chapter_id=?", (cid,)
        ).fetchone()["c"]
        ch["knowledge_count"] = conn.execute(
            "SELECT COUNT(*) c FROM knowledge_points WHERE archived=0 AND chapter_id=?", (cid,)
        ).fetchone()["c"]
        ch["knowledge_mastered"] = conn.execute(
            "SELECT COUNT(*) c FROM knowledge_points WHERE archived=0 AND chapter_id=? AND mastery_status='mastered'", (cid,)
        ).fetchone()["c"]
        ch["note_count"] = conn.execute(
            "SELECT COUNT(*) c FROM documents WHERE archived=0 AND doc_type='note' AND chapter_id=?", (cid,)
        ).fetchone()["c"]
        ch["wrong_count"] = conn.execute(
            "SELECT COUNT(*) c FROM wrong_book w JOIN questions q ON q.id=w.question_id "
            "WHERE w.status!='mastered' AND q.chapter_id=?", (cid,)
        ).fetchone()["c"]
        a = conn.execute(
            "SELECT COUNT(*) total, COALESCE(SUM(CASE WHEN a.is_correct=1 THEN 1 ELSE 0 END),0) correct "
            "FROM attempts a JOIN questions q ON q.id=a.question_id WHERE q.chapter_id=?", (cid,)
        ).fetchone()
        ch["attempt_count"] = a["total"]
        ch["correct_count"] = a["correct"]
        ch["accuracy"] = round(a["correct"] * 100 / a["total"], 1) if a["total"] else None
        ch["mastery_pct"] = (
            round(ch["knowledge_mastered"] * 100 / ch["knowledge_count"], 1) if ch["knowledge_count"] else 0
        )
    return chapters


def set_chapter_notes(conn: sqlite3.Connection, chapter_id: int, data: dict[str, Any]) -> dict[str, Any]:
    """用户自主标记某章笔记完成；随后同步所有计划任务与阶段的自动判定。"""
    row = conn.execute("SELECT id FROM chapters WHERE id=?", (chapter_id,)).fetchone()
    if not row:
        raise ApiError("章节不存在", 404)
    raw = data.get("completed", data.get("notes_completed"))
    if raw is None:
        raise ApiError("缺少 completed")
    completed = bool(raw)
    conn.execute(
        "UPDATE chapters SET notes_completed=?, notes_completed_at=? WHERE id=?",
        (1 if completed else 0, now_ts() if completed else None, chapter_id),
    )
    conn.commit()
    sync_plan_progress(conn)
    for ch in list_chapters(conn):
        if int(ch["id"]) == int(chapter_id):
            return ch
    raise ApiError("章节不存在", 404)


# ---------- 题目 ----------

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
    conn.commit()
    return get_question(conn, cur.lastrowid)


def update_question(conn: sqlite3.Connection, qid: int, data: dict[str, Any]) -> dict[str, Any]:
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
    conn.execute(f"UPDATE questions SET {sets} WHERE id=?", list(fields.values()) + [qid])
    conn.commit()
    return get_question(conn, qid)


def delete_question(conn: sqlite3.Connection, qid: int, permanent: bool = False) -> dict[str, Any]:
    row = _get_question_row(conn, qid)
    if not row:
        raise ApiError("题目不存在", 404)
    if permanent and not row["attempt_count"] and not row["in_wrong_book"]:
        conn.execute("DELETE FROM questions WHERE id=?", (qid,))
    else:
        conn.execute("UPDATE questions SET active=0,user_modified=1,updated_at=? WHERE id=?", (now_ts(), qid))
    conn.commit()
    return {"ok": True}


# ---------- 知识点与资料 ----------

def list_knowledge(conn: sqlite3.Connection, params: dict[str, Any]) -> dict[str, Any]:
    where = ["kp.archived=0"]
    args: list[Any] = []
    if params.get("chapter_id"):
        where.append("kp.chapter_id=?")
        args.append(_safe_int(params.get("chapter_id")))
    if params.get("status"):
        where.append("kp.mastery_status=?")
        args.append(params["status"])
    if params.get("search"):
        kw = f"%{str(params['search']).strip()}%"
        where.append("(kp.title LIKE ? OR kp.content LIKE ? OR kp.summary LIKE ?)")
        args.extend([kw, kw, kw])
    sql_where = " AND ".join(where)
    rows = conn.execute(
        "SELECT kp.id,kp.uid,kp.chapter_id,kp.document_id,kp.title,kp.summary,kp.content,kp.tags_json,kp.importance,"
        "kp.mastery_status,kp.last_viewed_at,kp.updated_at,kp.user_modified,c.name AS chapter_name,d.title AS document_title "
        "FROM knowledge_points kp LEFT JOIN chapters c ON c.id=kp.chapter_id LEFT JOIN documents d ON d.id=kp.document_id "
        f"WHERE {sql_where} ORDER BY kp.chapter_id IS NULL, kp.chapter_id, kp.document_id, kp.id",
        args,
    ).fetchall()
    items = []
    for r in rows:
        d = dict(r)
        d["tags"] = json_loads(d.pop("tags_json"), [])
        d["user_modified"] = bool(d.get("user_modified"))
        d["chapter_name"] = d.get("chapter_name") or "未分类"
        items.append(d)
    return {"items": items, "total": len(items)}


def get_knowledge(conn: sqlite3.Connection, kp_id: int) -> dict[str, Any]:
    row = conn.execute(
        "SELECT kp.*, c.name AS chapter_name, d.title AS document_title FROM knowledge_points kp "
        "LEFT JOIN chapters c ON c.id=kp.chapter_id LEFT JOIN documents d ON d.id=kp.document_id WHERE kp.id=?",
        (kp_id,),
    ).fetchone()
    if not row:
        raise ApiError("知识点不存在", 404)
    d = dict(row)
    d["tags"] = json_loads(d.pop("tags_json"), [])
    d["archived"] = bool(d["archived"])
    d["user_modified"] = bool(d["user_modified"])
    return d


def create_knowledge(conn: sqlite3.Connection, data: dict[str, Any]) -> dict[str, Any]:
    title = str(data.get("title") or "").strip()
    if not title:
        raise ApiError("知识点标题不能为空")
    ts = now_ts()
    uid = f"kp-user:{uuid.uuid4().hex[:12]}"
    content = str(data.get("content") or "")
    cur = conn.execute(
        "INSERT INTO knowledge_points(uid,chapter_id,document_id,title,content,summary,tags_json,importance,"
        "mastery_status,created_at,updated_at,user_modified) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
        (uid, _safe_int(data.get("chapter_id")) or None, _safe_int(data.get("document_id")) or None, title, content,
         str(data.get("summary") or content[:160]), json_dumps(data.get("tags") or ["自建"]),
         str(data.get("importance") or "normal"), "not_started", ts, ts, 1),
    )
    conn.commit()
    sync_plan_progress(conn)
    return get_knowledge(conn, cur.lastrowid)


def update_knowledge(conn: sqlite3.Connection, kp_id: int, data: dict[str, Any]) -> dict[str, Any]:
    get_knowledge(conn, kp_id)
    fields: dict[str, Any] = {}
    for key in ("title", "content", "summary", "importance"):
        if key in data:
            fields[key] = str(data[key] or "")
    if "chapter_id" in data:
        fields["chapter_id"] = _safe_int(data["chapter_id"]) or None
    if "tags" in data:
        fields["tags_json"] = json_dumps(data["tags"] or [])
    if "archived" in data:
        fields["archived"] = 1 if data["archived"] else 0
    if "mastery_status" in data:
        if data["mastery_status"] not in MASTERY_STATUSES:
            raise ApiError("无效的掌握状态")
        fields["mastery_status"] = data["mastery_status"]
        fields["last_viewed_at"] = now_ts()
    if data.get("mark_viewed"):
        fields["last_viewed_at"] = now_ts()
    content_fields = {"title", "content", "summary", "importance", "chapter_id", "tags_json", "archived"}
    if any(k in fields for k in content_fields):
        fields["user_modified"] = 1
    if fields:
        fields["updated_at"] = now_ts()
        sets = ", ".join(f"{k}=?" for k in fields)
        conn.execute(f"UPDATE knowledge_points SET {sets} WHERE id=?", list(fields.values()) + [kp_id])
        conn.commit()
    sync_plan_progress(conn)
    return get_knowledge(conn, kp_id)


def delete_knowledge(conn: sqlite3.Connection, kp_id: int) -> dict[str, Any]:
    get_knowledge(conn, kp_id)
    conn.execute("UPDATE knowledge_points SET archived=1,user_modified=1,updated_at=? WHERE id=?", (now_ts(), kp_id))
    conn.commit()
    sync_plan_progress(conn)
    return {"ok": True}


def list_documents(conn: sqlite3.Connection, params: dict[str, Any]) -> dict[str, Any]:
    where = ["d.archived=0"]
    args: list[Any] = []
    if params.get("doc_type"):
        where.append("d.doc_type=?")
        args.append(params["doc_type"])
    if params.get("chapter_id"):
        where.append("d.chapter_id=?")
        args.append(_safe_int(params.get("chapter_id")))
    if params.get("search"):
        kw = f"%{str(params['search']).strip()}%"
        where.append("(d.title LIKE ? OR d.summary LIKE ? OR d.content_md LIKE ?)")
        args.extend([kw, kw, kw])
    rows = conn.execute(
        "SELECT d.id,d.uid,d.doc_type,d.title,d.chapter_id,d.source_path,d.summary,d.tags_json,d.imported_at,d.updated_at,"
        "d.archived,d.user_modified,c.name AS chapter_name FROM documents d LEFT JOIN chapters c ON c.id=d.chapter_id "
        f"WHERE {' AND '.join(where)} ORDER BY d.doc_type, d.chapter_id IS NULL, d.chapter_id, d.title",
        args,
    ).fetchall()
    items = []
    for r in rows:
        d = dict(r)
        d["tags"] = json_loads(d.pop("tags_json"), [])
        d["user_modified"] = bool(d.get("user_modified"))
        d["archived"] = bool(d.get("archived"))
        d["chapter_name"] = d.get("chapter_name") or "未分类"
        items.append(d)
    return {"items": items, "total": len(items)}


def get_document(conn: sqlite3.Connection, doc_id: int) -> dict[str, Any]:
    row = conn.execute(
        "SELECT d.*, c.name AS chapter_name FROM documents d LEFT JOIN chapters c ON c.id=d.chapter_id WHERE d.id=?",
        (doc_id,),
    ).fetchone()
    if not row:
        raise ApiError("资料不存在", 404)
    d = dict(row)
    d["tags"] = json_loads(d.pop("tags_json"), [])
    d["archived"] = bool(d["archived"])
    d["user_modified"] = bool(d["user_modified"])
    return d


def create_document(conn: sqlite3.Connection, data: dict[str, Any]) -> dict[str, Any]:
    title = str(data.get("title") or "").strip()
    if not title:
        raise ApiError("资料标题不能为空")
    ts = now_ts()
    uid = f"doc-user:{uuid.uuid4().hex[:12]}"
    cur = conn.execute(
        "INSERT INTO documents(uid,doc_type,title,chapter_id,source_path,content_md,summary,tags_json,"
        "imported_at,updated_at,user_modified) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
        (
            uid,
            str(data.get("doc_type") or "other"),
            title,
            _safe_int(data.get("chapter_id")) or None,
            "",
            str(data.get("content_md") or ""),
            str(data.get("summary") or ""),
            json_dumps(data.get("tags") or []),
            ts,
            ts,
            1,
        ),
    )
    conn.commit()
    return get_document(conn, cur.lastrowid)


def update_document(conn: sqlite3.Connection, doc_id: int, data: dict[str, Any]) -> dict[str, Any]:
    get_document(conn, doc_id)
    fields: dict[str, Any] = {}
    for key in ("title", "content_md", "summary", "doc_type"):
        if key in data:
            fields[key] = str(data[key] or "")
    if "chapter_id" in data:
        fields["chapter_id"] = _safe_int(data["chapter_id"]) or None
    if "tags" in data:
        fields["tags_json"] = json_dumps(data["tags"] or [])
    if "archived" in data:
        fields["archived"] = 1 if data["archived"] else 0
    if fields:
        fields["user_modified"] = 1
        fields["updated_at"] = now_ts()
        sets = ", ".join(f"{k}=?" for k in fields)
        conn.execute(f"UPDATE documents SET {sets} WHERE id=?", list(fields.values()) + [doc_id])
        conn.commit()
    return get_document(conn, doc_id)


# ---------- 套卷 ----------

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


# ---------- 答题会话 ----------

def _session_row(conn: sqlite3.Connection, sid: int) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM quiz_sessions WHERE id=?", (sid,)).fetchone()


def _attempt_dict(row: sqlite3.Row) -> dict[str, Any]:
    d = dict(row)
    d["user_answer"] = json_loads(d.pop("user_answer_json", "null"), [])
    if d.get("user_answer") is None:
        d["user_answer"] = []
    d["auto_graded"] = bool(d.get("auto_graded", 1))
    if d.get("is_correct") is not None:
        d["is_correct"] = bool(d["is_correct"])
    return d


def _session_detail(conn: sqlite3.Connection, sid: int, include_archive: bool = True) -> dict[str, Any]:
    s = _session_row(conn, sid)
    if not s:
        raise ApiError("答题记录不存在", 404)
    d = dict(s)
    d["mode_label"] = MODE_LABELS.get(d["mode"], d["mode"])
    paper = None
    if d.get("paper_id"):
        p = conn.execute("SELECT id,title,paper_type FROM papers WHERE id=?", (d["paper_id"],)).fetchone()
        if p:
            paper = dict(p)
    d["paper"] = paper
    qrows = conn.execute(
        "SELECT q.*, c.name AS chapter_name, sq.position FROM session_questions sq JOIN questions q ON q.id=sq.question_id "
        "LEFT JOIN chapters c ON c.id=q.chapter_id WHERE sq.session_id=? ORDER BY sq.position", (sid,)
    ).fetchall()
    attempts = {
        a["question_id"]: _attempt_dict(a)
        for a in conn.execute("SELECT * FROM attempts WHERE session_id=?", (sid,)).fetchall()
    }
    wrong_map = {
        r["question_id"]: r["status"]
        for r in conn.execute("SELECT question_id,status FROM wrong_book").fetchall()
    }
    questions = []
    for r in qrows:
        q = _question_dict(r)
        q["attempt"] = attempts.get(q["id"])
        q["in_wrong_book"] = q["id"] in wrong_map
        q["wrong_book_status"] = wrong_map.get(q["id"])
        questions.append(q)
    d["questions"] = questions
    d["answered_count"] = len(attempts)
    d["elapsed_seconds"] = 0
    if d.get("started_at"):
        try:
            started = datetime.fromisoformat(d["started_at"])
            end = datetime.fromisoformat(d["completed_at"]) if d.get("completed_at") else _now_dt()
            d["elapsed_seconds"] = max(0, int((end - started).total_seconds()))
        except (TypeError, ValueError):
            d["elapsed_seconds"] = d.get("time_spent_seconds") or 0
    if include_archive:
        _attach_archive(conn, d)
    return d


def _correctness(question: sqlite3.Row, user_answer: list[str]) -> bool:
    qtype = question["question_type"]
    correct = json_loads(question["answer_json"], {}).get("answers", [])
    if not correct:
        correct = []
    if qtype == "single":
        return bool(user_answer) and user_answer[0].strip().upper() == str(correct[0]).strip().upper()
    if qtype == "multiple":
        return {a.strip().upper() for a in user_answer} == {str(a).strip().upper() for a in correct}
    if qtype == "judge":
        return bool(user_answer) and _norm_judge(user_answer[0]) == _norm_judge(str(correct[0]))
    if qtype == "fill":
        user_norm = _norm_text(" ".join(user_answer))
        return any(user_norm == _norm_text(str(c)) for c in correct)
    return False


def _review_due(dt: datetime | None = None) -> str:
    return ((dt or _now_dt()) + timedelta(days=1)).isoformat(timespec="seconds")


def _session_questions(conn: sqlite3.Connection, sid: int) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT q.* FROM session_questions sq JOIN questions q ON q.id=sq.question_id WHERE sq.session_id=? ORDER BY sq.position", (sid,)
    ).fetchall()


def _sync_wrongbook(conn: sqlite3.Connection, session: sqlite3.Row, question: sqlite3.Row, attempt: dict[str, Any]) -> None:
    """按一次作答结果更新错题本。复习类会话中答对则推进间隔。"""
    if attempt.get("is_correct") is None:
        return
    sid = session["id"]
    qid = question["id"]
    now = now_ts()
    existing = conn.execute("SELECT * FROM wrong_book WHERE question_id=?", (qid,)).fetchone()
    is_wrong = not bool(attempt.get("is_correct"))
    if is_wrong:
        if existing:
            conn.execute(
                "UPDATE wrong_book SET status='pending',stage=0,correct_streak=0,review_count=COALESCE(review_count,0)+1,"
                "updated_at=?,last_reviewed_at=?,next_review_at=?,mastered_at=NULL,last_review_session_id=? WHERE question_id=?",
                (now, now, _review_due(), sid, qid),
            )
        else:
            conn.execute(
                "INSERT INTO wrong_book(question_id,reason,note,status,stage,review_count,correct_streak,added_at,updated_at,"
                "last_reviewed_at,next_review_at,source,last_review_session_id) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (qid, "答错自动收录", "", "pending", 0, 1, 0, now, now, now, _review_due(), "auto", sid),
            )
        return
    if not existing:
        return
    if session["mode"] not in {"review", "wrong"}:
        return
    if existing["last_review_session_id"] == sid:
        return
    new_stage = int(existing["stage"] or 0) + 1
    streak = int(existing["correct_streak"] or 0) + 1
    if new_stage >= len(REVIEW_INTERVALS) + 1:
        conn.execute(
            "UPDATE wrong_book SET status='mastered',stage=?,correct_streak=?,review_count=COALESCE(review_count,0)+1,"
            "updated_at=?,last_reviewed_at=?,next_review_at=NULL,mastered_at=?,last_review_session_id=? WHERE question_id=?",
            (new_stage, streak, now, now, now, sid, qid),
        )
    else:
        interval_days = REVIEW_INTERVALS[new_stage - 1]
        next_at = (_now_dt() + timedelta(days=interval_days)).isoformat(timespec="seconds")
        conn.execute(
            "UPDATE wrong_book SET status='pending',stage=?,correct_streak=?,review_count=COALESCE(review_count,0)+1,"
            "updated_at=?,last_reviewed_at=?,next_review_at=?,mastered_at=NULL,last_review_session_id=? WHERE question_id=?",
            (new_stage, streak, now, now, next_at, sid, qid),
        )


def _recalc_session(conn: sqlite3.Connection, sid: int) -> None:
    row = conn.execute(
        "SELECT COUNT(*) total, COALESCE(SUM(q.score),0) total_score, "
        "COALESCE(SUM(CASE WHEN q.question_type IN ('single','multiple','judge','fill') THEN 1 ELSE 0 END),0) objective_count, "
        "COALESCE(SUM(CASE WHEN q.question_type IN ('single','multiple','judge','fill') AND a.is_correct=1 THEN 1 ELSE 0 END),0) objective_correct, "
        "COALESCE(SUM(CASE WHEN q.question_type='short' THEN 1 ELSE 0 END),0) subjective_count, "
        "COALESCE(SUM(COALESCE(a.score,0)),0) earned "
        "FROM session_questions sq JOIN questions q ON q.id=sq.question_id LEFT JOIN attempts a ON a.session_id=sq.session_id AND a.question_id=sq.question_id "
        "WHERE sq.session_id=?",
        (sid,),
    ).fetchone()
    conn.execute(
        "UPDATE quiz_sessions SET total_questions=?,total_score=?,earned_score=?,objective_count=?,objective_correct=?,subjective_count=? WHERE id=?",
        (row["total"], row["total_score"], row["earned"], row["objective_count"], row["objective_correct"], row["subjective_count"], sid),
    )


# ---------- 考试归档与 AI 评价存档 ----------

def _archive_row(conn: sqlite3.Connection, sid: int) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM exam_archives WHERE session_id=?", (sid,)).fetchone()


def _archive_dict(row: sqlite3.Row) -> dict[str, Any]:
    d = dict(row)
    d["snapshot"] = json_loads(d.pop("snapshot_json", "{}"), {})
    d["evaluation_meta"] = json_loads(d.pop("evaluation_meta_json", "{}"), {})
    return d


def _build_comparison(conn: sqlite3.Connection, detail: dict[str, Any], stats: dict[str, Any]) -> dict[str, Any]:
    current_time = detail.get("completed_at") or detail.get("started_at") or ""
    prev_row = conn.execute(
        "SELECT * FROM quiz_sessions WHERE id!=? AND status='completed' "
        "AND COALESCE(completed_at, started_at) <= ? "
        "ORDER BY COALESCE(completed_at, started_at) DESC, id DESC LIMIT 1",
        (detail["id"], current_time),
    ).fetchone()
    if prev_row is None:
        return {
            "available": False,
            "trend": "first",
            "improved": None,
            "previous": None,
            "current_score_pct": stats.get("score_pct"),
            "current_objective_accuracy": stats.get("objective_accuracy"),
            "delta_score_pct": None,
            "delta_objective_accuracy": None,
            "summary": "这是首次完成测评，暂无上一阶段数据可供对比。",
        }
    prev_archive = _archive_row(conn, prev_row["id"])
    prev_stats: dict[str, Any] = {}
    if prev_archive is not None:
        prev_snap = json_loads(prev_archive["snapshot_json"], {})
        prev_stats = prev_snap.get("stats") or {}
    if not prev_stats:
        p_total = float(prev_row["total_score"] or 0)
        p_earned = float(prev_row["earned_score"] or 0)
        p_obj_count = int(prev_row["objective_count"] or 0)
        p_obj_correct = int(prev_row["objective_correct"] or 0)
        p_pending_row = conn.execute(
            "SELECT COUNT(*) AS n FROM attempts WHERE session_id=? AND auto_graded=0 AND self_score IS NULL",
            (prev_row["id"],),
        ).fetchone()
        prev_stats = {
            "score_pct": round(p_earned * 100 / p_total, 1) if p_total else 0.0,
            "objective_accuracy": round(p_obj_correct * 100 / p_obj_count, 1) if p_obj_count else None,
            "earned_score": p_earned,
            "total_score": p_total,
            "subjective_pending": int(p_pending_row["n"] or 0) if p_pending_row else 0,
        }
    prev = {
        "session_id": prev_row["id"],
        "title": prev_row["title"],
        "mode": prev_row["mode"],
        "mode_label": MODE_LABELS.get(prev_row["mode"], prev_row["mode"]),
        "completed_at": prev_row["completed_at"],
        "score_pct": prev_stats.get("score_pct"),
        "objective_accuracy": prev_stats.get("objective_accuracy"),
        "earned_score": prev_stats.get("earned_score"),
        "total_score": prev_stats.get("total_score"),
        "subjective_pending": prev_stats.get("subjective_pending") or 0,
        "source": "archive" if prev_archive is not None else "live",
    }
    cur_pct = float(stats.get("score_pct") or 0)
    prev_pct = float(prev.get("score_pct") or 0)
    delta = round(cur_pct - prev_pct, 1)
    cur_acc = stats.get("objective_accuracy")
    prev_acc = prev.get("objective_accuracy")
    delta_acc = round(float(cur_acc) - float(prev_acc), 1) if cur_acc is not None and prev_acc is not None else None
    if delta > 0:
        trend, improved = "improved", True
    elif delta < 0:
        trend, improved = "declined", False
    else:
        trend, improved = "stable", None
    parts = [f"得分率 {prev_pct:.1f}% → {cur_pct:.1f}%（{delta:+.1f} 个百分点）"]
    if delta_acc is not None:
        parts.append(f"客观题正确率 {float(prev_acc):.1f}% → {float(cur_acc):.1f}%（{delta_acc:+.1f} 个百分点）")
    summary = "；".join(parts)
    if improved is True:
        summary += "，较上一阶段有进步。"
    elif improved is False:
        summary += "，较上一阶段有所回落。"
    else:
        summary += "，与上一阶段基本持平。"
    pending = int(stats.get("subjective_pending") or 0)
    prev_pending = int(prev.get("subjective_pending") or 0)
    if pending or prev_pending:
        summary += f" 注意：本次有 {pending} 道、上次有 {prev_pending} 道主观题尚未自评，得分对比可能不完整。"
    return {
        "available": True,
        "trend": trend,
        "improved": improved,
        "previous": prev,
        "current_score_pct": cur_pct,
        "current_objective_accuracy": cur_acc,
        "delta_score_pct": delta,
        "delta_objective_accuracy": delta_acc,
        "summary": summary,
    }


def _build_archive_snapshot(conn: sqlite3.Connection, detail: dict[str, Any]) -> dict[str, Any]:
    questions = detail.get("questions") or []
    chapters: dict[str, dict[str, Any]] = {}
    weak_items: list[dict[str, Any]] = []
    answered_count = 0
    for q in questions:
        qtype = q.get("question_type") or ""
        is_obj = qtype in OBJECTIVE_TYPES
        att = q.get("attempt") or None
        raw_answers = (att or {}).get("user_answer") or []
        ua = [str(x).strip() for x in raw_answers if str(x).strip()]
        answered = bool(ua)
        if answered:
            answered_count += 1
        cid = q.get("chapter_id")
        cname = q.get("chapter_name") or "未分类"
        key = str(cid) if cid is not None else f"name:{cname}"
        ch = chapters.setdefault(key, {
            "chapter_id": cid,
            "chapter_name": cname,
            "total": 0,
            "objective_count": 0,
            "objective_correct": 0,
            "objective_wrong": 0,
            "unanswered": 0,
            "subjective_count": 0,
            "subjective_pending": 0,
            "earned_score": 0.0,
            "possible_score": 0.0,
        })
        q_score = float(q.get("score") or 1)
        ch["total"] += 1
        ch["possible_score"] += q_score
        if att:
            ch["earned_score"] += float(att.get("score") or 0)
        if is_obj:
            ch["objective_count"] += 1
            if att and att.get("is_correct"):
                ch["objective_correct"] += 1
        else:
            ch["subjective_count"] += 1
            if att and att.get("self_score") is None:
                ch["subjective_pending"] += 1
        if not answered:
            ch["unanswered"] += 1
        weak_status: str | None = None
        if is_obj:
            if not answered:
                weak_status = "unanswered"
            elif not (att and att.get("is_correct")):
                weak_status = "wrong"
        elif answered and att and att.get("self_score") is not None and float(att.get("score") or 0) < float(att.get("max_score") or q_score) - 1e-9:
            weak_status = "partial"
        if weak_status:
            weak_items.append({
                "question_id": q.get("id"),
                "question_type": qtype,
                "chapter_id": cid,
                "chapter_name": cname,
                "stem": str(q.get("stem") or "")[:400],
                "user_answer": ua,
                "correct_answer": q.get("answer") or [],
                "status": weak_status,
                "is_correct": att.get("is_correct") if att else None,
                "score": att.get("score") if att else 0,
                "max_score": att.get("max_score") if att else q_score,
                "self_score": att.get("self_score") if att else None,
                "self_comment": (att.get("self_comment") or "") if att else "",
            })
    chapter_list: list[dict[str, Any]] = []
    for ch in chapters.values():
        ch["objective_wrong"] = ch["objective_count"] - ch["objective_correct"]
        ch["objective_accuracy"] = round(ch["objective_correct"] * 100 / ch["objective_count"], 1) if ch["objective_count"] else None
        ch["possible_score"] = round(ch["possible_score"], 2)
        ch["earned_score"] = round(ch["earned_score"], 2)
        ch["weak"] = bool(ch["objective_wrong"] > 0 or ch["unanswered"] > 0 or ch["subjective_pending"] > 0)
        chapter_list.append(ch)
    weak_chapters = sorted(
        [c for c in chapter_list if c["weak"]],
        key=lambda c: (-c["objective_wrong"], c["objective_accuracy"] if c["objective_accuracy"] is not None else 101, -c["unanswered"], c["chapter_name"]),
    )
    strengths = [
        c["chapter_name"] for c in sorted(chapter_list, key=lambda c: (-(c["objective_accuracy"] or 0), -c["objective_count"], c["chapter_name"]))
        if c["objective_count"] >= 2 and c["objective_wrong"] == 0 and c["unanswered"] == 0
    ][:5]
    total_score = float(detail.get("total_score") or 0)
    earned = float(detail.get("earned_score") or 0)
    objective_count = int(detail.get("objective_count") or 0)
    objective_correct = int(detail.get("objective_correct") or 0)
    subjective_pending = sum(int(c["subjective_pending"]) for c in chapter_list)
    stats = {
        "total_questions": len(questions),
        "answered_count": answered_count,
        "unanswered_count": len(questions) - answered_count,
        "total_score": total_score,
        "earned_score": earned,
        "score_pct": round(earned * 100 / total_score, 1) if total_score else 0.0,
        "objective_count": objective_count,
        "objective_correct": objective_correct,
        "objective_accuracy": round(objective_correct * 100 / objective_count, 1) if objective_count else None,
        "subjective_count": int(detail.get("subjective_count") or 0),
        "subjective_pending": subjective_pending,
        "time_spent_seconds": int(detail.get("time_spent_seconds") or detail.get("elapsed_seconds") or 0),
    }
    paper = detail.get("paper") or {}
    return {
        "version": 1,
        "archive_time": now_ts(),
        "session": {
            "id": detail.get("id"),
            "title": detail.get("title"),
            "mode": detail.get("mode"),
            "mode_label": detail.get("mode_label"),
            "paper_id": detail.get("paper_id"),
            "paper_title": paper.get("title") if isinstance(paper, dict) else "",
            "started_at": detail.get("started_at"),
            "submitted_at": detail.get("submitted_at"),
            "completed_at": detail.get("completed_at"),
        },
        "stats": stats,
        "chapters": chapter_list,
        "weak_chapters": weak_chapters,
        "strengths": strengths,
        "weak_items": weak_items,
        "comparison": _build_comparison(conn, detail, stats),
    }


def archive_session(conn: sqlite3.Connection, sid: int, *, pending: bool = False, mark_stale: bool = False) -> dict[str, Any]:
    detail = _session_detail(conn, sid, include_archive=False)
    if detail.get("status") != "completed":
        raise ApiError("仅已完成的考试可以归档", 409)
    snapshot = _build_archive_snapshot(conn, detail)
    now = now_ts()
    existing = _archive_row(conn, sid)
    if existing:
        status = existing["evaluation_status"] or ""
        if mark_stale and status in {"done", "stale"}:
            status = "stale"
        if pending and status in {"", "pending"}:
            status = "pending"
        conn.execute(
            "UPDATE exam_archives SET snapshot_json=?, evaluation_status=?, updated_at=? WHERE session_id=?",
            (json_dumps(snapshot), status, now, sid),
        )
    else:
        status = "pending" if pending else ""
        conn.execute(
            "INSERT INTO exam_archives(session_id,snapshot_json,evaluation_md,evaluation_meta_json,evaluation_status,evaluation_error,evaluation_at,created_at,updated_at) "
            "VALUES(?,?,?,?,?,?,?,?,?)",
            (sid, json_dumps(snapshot), "", "{}", status, "", None, now, now),
        )
    conn.commit()
    row = _archive_row(conn, sid)
    return _archive_dict(row) if row else {}


def _attach_archive(conn: sqlite3.Connection, detail: dict[str, Any]) -> None:
    if detail.get("status") != "completed":
        detail.update({
            "archive": None, "evaluation_status": "", "evaluation_md": "", "evaluation_error": "",
            "evaluation_at": None, "evaluation_meta": {}, "archived_at": None,
        })
        return
    row = _archive_row(conn, detail["id"])
    if row is None:
        archive_session(conn, detail["id"])
        row = _archive_row(conn, detail["id"])
    archive = _archive_dict(row) if row else {}
    detail["archive"] = archive or None
    detail["evaluation_status"] = archive.get("evaluation_status", "")
    detail["evaluation_md"] = archive.get("evaluation_md", "")
    detail["evaluation_error"] = archive.get("evaluation_error", "")
    detail["evaluation_at"] = archive.get("evaluation_at")
    detail["evaluation_meta"] = archive.get("evaluation_meta") or {}
    detail["archived_at"] = archive.get("created_at")


def create_session(conn: sqlite3.Connection, data: dict[str, Any]) -> dict[str, Any]:
    paper_id = _safe_int(data.get("paper_id")) or None
    task_id = _safe_int(data.get("task_id")) or None
    if task_id and not conn.execute("SELECT 1 FROM plan_tasks WHERE id=?", (task_id,)).fetchone():
        raise ApiError("关联任务不存在", 404)
    qrows: list[sqlite3.Row] = []
    title = str(data.get("title") or "").strip()
    mode = str(data.get("mode") or "practice")
    if paper_id:
        paper = conn.execute("SELECT * FROM papers WHERE id=?", (paper_id,)).fetchone()
        if not paper:
            raise ApiError("套卷不存在", 404)
        qrows = conn.execute(
            "SELECT q.*, c.name AS chapter_name FROM paper_questions pq JOIN questions q ON q.id=pq.question_id "
            "LEFT JOIN chapters c ON c.id=q.chapter_id WHERE pq.paper_id=? AND q.active=1 ORDER BY pq.position", (paper_id,)
        ).fetchall()
        title = title or paper["title"]
        if data.get("mode") is None:
            mode = paper["paper_type"]
    else:
        args: list[Any] = []
        where = ["q.active=1"]
        if data.get("question_ids"):
            ids = [_safe_int(x) for x in data["question_ids"] if _safe_int(x)]
            if not ids:
                raise ApiError("请选择题目")
            marks = ",".join("?" for _ in ids)
            qrows = conn.execute(
                f"SELECT q.*, c.name AS chapter_name FROM questions q LEFT JOIN chapters c ON c.id=q.chapter_id WHERE q.id IN ({marks})", ids
            ).fetchall()
            order = {qid: i for i, qid in enumerate(ids)}
            qrows = sorted(qrows, key=lambda r: order.get(r["id"], 999999))
        else:
            if mode in {"review", "wrong"}:
                due_only = mode == "review" and not data.get("include_not_due")
                sql = (
                    "SELECT q.*, c.name AS chapter_name FROM wrong_book w JOIN questions q ON q.id=w.question_id "
                    "LEFT JOIN chapters c ON c.id=q.chapter_id WHERE q.active=1 AND w.status!='mastered'"
                )
                if due_only:
                    sql += " AND (w.next_review_at IS NULL OR w.next_review_at='' OR substr(w.next_review_at,1,10)<=?)"
                    args.append(_wrong_due_day(data))
                sql += " ORDER BY COALESCE(w.next_review_at,''), w.stage, w.added_at"
                if data.get("count"):
                    sql += " LIMIT ?"
                    args.append(min(200, max(1, _safe_int(data.get("count")))))
                qrows = conn.execute(sql, args).fetchall()
            else:
                chapter_ids = data.get("chapter_ids")
                if isinstance(chapter_ids, list) and chapter_ids:
                    ids = [cid for cid in (_safe_int(x) for x in chapter_ids) if cid]
                    if ids:
                        where.append("q.chapter_id IN (" + ",".join("?" for _ in ids) + ")")
                        args.extend(ids)
                elif data.get("chapter_id"):
                    where.append("q.chapter_id=?")
                    args.append(_safe_int(data.get("chapter_id")))
                if data.get("question_type"):
                    where.append("q.question_type=?")
                    args.append(data["question_type"])
                if data.get("source_type"):
                    where.append("q.source_type=?")
                    args.append(data["source_type"])
                if data.get("only_unseen"):
                    where.append("NOT EXISTS(SELECT 1 FROM attempts a WHERE a.question_id=q.id)")
                if data.get("in_wrong"):
                    where.append("EXISTS(SELECT 1 FROM wrong_book w WHERE w.question_id=q.id AND w.status!='mastered')")
                order = "q.chapter_id IS NULL, q.chapter_id, q.id" if data.get("order") == "sequential" else "RANDOM()"
                limit = min(200, max(1, _safe_int(data.get("count"), 15)))
                qrows = conn.execute(
                    f"SELECT q.*, c.name AS chapter_name FROM questions q LEFT JOIN chapters c ON c.id=q.chapter_id "
                    f"WHERE {' AND '.join(where)} ORDER BY {order} LIMIT ?", args + [limit]
                ).fetchall()
        if not title:
            label = MODE_LABELS.get(mode, "练习")
            title = str(data.get("custom_title") or "").strip() or label
    if not qrows:
        if mode == "review":
            raise ApiError("暂无到期的错题，先去练习或选择“全部错题”练习吧")
        raise ApiError("没有符合条件的题目")
    ts = now_ts()
    total_score = sum(float(q["score"] or 1) for q in qrows)
    objective_count = sum(1 for q in qrows if q["question_type"] in OBJECTIVE_TYPES)
    cur = conn.execute(
        "INSERT INTO quiz_sessions(paper_id,task_id,title,mode,status,total_questions,total_score,objective_count,subjective_count,started_at) "
        "VALUES(?,?,?,?,?,?,?,?,?,?)",
        (paper_id, task_id, title, mode, "in_progress", len(qrows), total_score, objective_count, len(qrows) - objective_count, ts),
    )
    sid = cur.lastrowid
    for pos, q in enumerate(qrows, start=1):
        conn.execute("INSERT INTO session_questions(session_id,question_id,position) VALUES(?,?,?)", (sid, q["id"], pos))
    conn.commit()
    return _session_detail(conn, sid)


def list_sessions(conn: sqlite3.Connection, params: dict[str, Any]) -> dict[str, Any]:
    limit = min(200, max(1, _safe_int(params.get("limit"), 50)))
    rows = conn.execute("SELECT * FROM quiz_sessions ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    items = []
    for r in rows:
        d = dict(r)
        d["mode_label"] = MODE_LABELS.get(d["mode"], d["mode"])
        d["accuracy"] = round(d["objective_correct"] * 100 / d["objective_count"], 1) if d["objective_count"] else None
        if d.get("paper_id"):
            p = conn.execute("SELECT title FROM papers WHERE id=?", (d["paper_id"],)).fetchone()
            d["paper_title"] = p["title"] if p else ""
        if d["status"] == "completed":
            ar = _archive_row(conn, d["id"])
            if ar is None:
                try:
                    archive_session(conn, d["id"])
                    ar = _archive_row(conn, d["id"])
                except ApiError:
                    ar = None
            d["archived_at"] = ar["created_at"] if ar else None
            d["evaluation_status"] = (ar["evaluation_status"] or "") if ar else ""
            d["evaluation_at"] = ar["evaluation_at"] if ar else None
            d["evaluation_has_content"] = bool(ar and (ar["evaluation_md"] or "").strip())
        else:
            d["archived_at"] = None
            d["evaluation_status"] = ""
            d["evaluation_at"] = None
            d["evaluation_has_content"] = False
        items.append(d)
    return {"items": items, "total": len(items)}


def list_archives(conn: sqlite3.Connection, params: dict[str, Any]) -> dict[str, Any]:
    """查询已归档考试；兼容旧库，查询前为缺失的已完成会话补建归档。"""
    missing = conn.execute(
        "SELECT s.id FROM quiz_sessions s LEFT JOIN exam_archives ea ON ea.session_id=s.id "
        "WHERE s.status='completed' AND ea.session_id IS NULL ORDER BY s.id"
    ).fetchall()
    for r in missing:
        archive_session(conn, r["id"])
    limit = min(200, max(1, _safe_int(params.get("limit"), 100)))
    where = ["s.status='completed'"]
    args: list[Any] = []
    q = str(params.get("q") or "").strip()
    if q:
        like = f"%{q}%"
        where.append("(s.title LIKE ? OR COALESCE(p.title,'') LIKE ? OR s.mode LIKE ?)")
        args.extend([like, like, like])
    if params.get("mode"):
        where.append("s.mode=?")
        args.append(str(params["mode"]))
    if params.get("evaluation_status"):
        where.append("ea.evaluation_status=?")
        args.append(str(params["evaluation_status"]))
    rows = conn.execute(
        "SELECT s.id, s.title, s.mode, s.paper_id, s.started_at, s.completed_at, s.time_spent_seconds, "
        "s.total_score, s.earned_score, s.objective_count, s.objective_correct, s.subjective_count, "
        "p.title AS paper_title, ea.snapshot_json, ea.evaluation_md, ea.evaluation_meta_json, "
        "ea.evaluation_status, ea.evaluation_error, ea.evaluation_at, ea.created_at AS archived_at, "
        "ea.updated_at AS archive_updated_at "
        "FROM quiz_sessions s JOIN exam_archives ea ON ea.session_id=s.id LEFT JOIN papers p ON p.id=s.paper_id "
        f"WHERE {' AND '.join(where)} ORDER BY COALESCE(s.completed_at,s.started_at) DESC, s.id DESC LIMIT ?",
        args + [limit],
    ).fetchall()
    items = []
    for r in rows:
        d = dict(r)
        snapshot = json_loads(d.pop("snapshot_json", "{}"), {})
        meta = json_loads(d.pop("evaluation_meta_json", "{}"), {})
        evaluation_md = d.pop("evaluation_md", "")
        d["mode_label"] = MODE_LABELS.get(d["mode"], d["mode"])
        d["stats"] = snapshot.get("stats") or {}
        d["weak_chapters"] = snapshot.get("weak_chapters") or []
        d["comparison"] = snapshot.get("comparison") or {}
        d["evaluation_meta"] = meta
        d["evaluation_preview"] = evaluation_md[:220]
        d["evaluation_has_content"] = bool(evaluation_md.strip())
        items.append(d)
    return {"items": items, "total": len(items)}


def get_session(conn: sqlite3.Connection, sid: int) -> dict[str, Any]:
    return _session_detail(conn, sid)


def save_answer(conn: sqlite3.Connection, sid: int, data: dict[str, Any]) -> dict[str, Any]:
    session = _session_row(conn, sid)
    if not session:
        raise ApiError("答题记录不存在", 404)
    if session["status"] != "in_progress":
        raise ApiError("该答题已提交，不能再修改作答", 409)
    qid = _safe_int(data.get("question_id") or data.get("qid"))
    if not qid:
        raise ApiError("缺少题目 id")
    ok = conn.execute("SELECT 1 FROM session_questions WHERE session_id=? AND question_id=?", (sid, qid)).fetchone()
    if not ok:
        raise ApiError("该题目不在本次答题中", 400)
    q = conn.execute("SELECT * FROM questions WHERE id=?", (qid,)).fetchone()
    user_answer = _ans_list(data.get("answer"))
    ts = now_ts()
    qtype = q["question_type"]
    if qtype in OBJECTIVE_TYPES:
        correct = _correctness(q, user_answer)
        score = float(q["score"] or 1) if correct else 0.0
        is_correct = 1 if correct else 0
        auto_graded = 1
        graded_at: str | None = ts
    else:
        is_correct = None
        score = 0.0
        auto_graded = 0
        graded_at = None
    existing = conn.execute("SELECT id FROM attempts WHERE session_id=? AND question_id=?", (sid, qid)).fetchone()
    if existing:
        conn.execute(
            "UPDATE attempts SET user_answer_json=?,is_correct=?,score=?,max_score=?,auto_graded=?,self_score=NULL,"
            "self_comment='',answered_at=?,graded_at=? WHERE id=?",
            (json_dumps(user_answer), is_correct, score, float(q["score"] or 1), auto_graded, ts, graded_at, existing["id"]),
        )
        attempt_id = existing["id"]
    else:
        cur = conn.execute(
            "INSERT INTO attempts(session_id,question_id,user_answer_json,is_correct,score,max_score,auto_graded,answered_at,graded_at) "
            "VALUES(?,?,?,?,?,?,?,?,?)",
            (sid, qid, json_dumps(user_answer), is_correct, score, float(q["score"] or 1), auto_graded, ts, graded_at),
        )
        attempt_id = cur.lastrowid
    _recalc_session(conn, sid)
    conn.commit()
    attempt = conn.execute("SELECT * FROM attempts WHERE id=?", (attempt_id,)).fetchone()
    result = {"attempt": _attempt_dict(attempt), "is_correct": None if is_correct is None else bool(is_correct),
              "correct_answer": json_loads(q["answer_json"], {}).get("answers", []),
              "explanation": q["explanation"], "auto_graded": bool(auto_graded)}
    return result


def grade_attempt(conn: sqlite3.Connection, sid: int, data: dict[str, Any]) -> dict[str, Any]:
    session = _session_row(conn, sid)
    if not session:
        raise ApiError("答题记录不存在", 404)
    qid = _safe_int(data.get("question_id") or data.get("qid"))
    attempt = conn.execute("SELECT * FROM attempts WHERE session_id=? AND question_id=?", (sid, qid)).fetchone()
    if not attempt:
        raise ApiError("该题尚未作答", 404)
    q = conn.execute("SELECT * FROM questions WHERE id=?", (qid,)).fetchone()
    max_score = float(attempt["max_score"] or q["score"] or 1)
    try:
        self_score = float(data.get("self_score"))
    except (TypeError, ValueError):
        raise ApiError("自评分无效")
    self_score = max(0.0, min(max_score, self_score))
    comment = str(data.get("comment") or data.get("self_comment") or "")
    full = self_score >= max_score - 1e-9
    ts = now_ts()
    conn.execute(
        "UPDATE attempts SET self_score=?,self_comment=?,score=?,is_correct=?,auto_graded=0,graded_at=? WHERE id=?",
        (self_score, comment, self_score, 1 if full else 0, ts, attempt["id"]),
    )
    _recalc_session(conn, sid)
    if session["status"] == "completed":
        new_attempt = _attempt_dict(conn.execute("SELECT * FROM attempts WHERE id=?", (attempt["id"],)).fetchone())
        _sync_wrongbook(conn, session, q, new_attempt)
    conn.commit()
    if session["status"] == "completed":
        archive_session(conn, sid, mark_stale=True)
        sync_plan_progress(conn)
    return {"ok": True, "session": _session_detail(conn, sid)}


def submit_session(conn: sqlite3.Connection, sid: int) -> dict[str, Any]:
    session = _session_row(conn, sid)
    if not session:
        raise ApiError("答题记录不存在", 404)
    if session["status"] == "completed":
        return _session_detail(conn, sid)
    qrows = _session_questions(conn, sid)
    ts = now_ts()
    for q in qrows:
        attempt = conn.execute("SELECT * FROM attempts WHERE session_id=? AND question_id=?", (sid, q["id"])).fetchone()
        if not attempt:
            if q["question_type"] in OBJECTIVE_TYPES:
                conn.execute(
                    "INSERT INTO attempts(session_id,question_id,user_answer_json,is_correct,score,max_score,auto_graded,answered_at,graded_at) "
                    "VALUES(?,?,?,?,?,?,?,?,?)", (sid, q["id"], "[]", 0, 0, float(q["score"] or 1), 1, ts, ts)
                )
            else:
                conn.execute(
                    "INSERT INTO attempts(session_id,question_id,user_answer_json,is_correct,score,max_score,auto_graded,answered_at) "
                    "VALUES(?,?,?,?,?,?,?,?)", (sid, q["id"], "[]", None, 0, float(q["score"] or 1), 0, ts)
                )
    _recalc_session(conn, sid)
    try:
        started = datetime.fromisoformat(session["started_at"])
        elapsed = max(0, int((_now_dt() - started).total_seconds()))
    except (TypeError, ValueError):
        elapsed = 0
    conn.execute(
        "UPDATE quiz_sessions SET status='completed',submitted_at=?,completed_at=?,time_spent_seconds=? WHERE id=?",
        (ts, ts, elapsed, sid),
    )
    # 提交时统一更新错题本 / 复习进度
    for q in qrows:
        attempt = conn.execute("SELECT * FROM attempts WHERE session_id=? AND question_id=?", (sid, q["id"])).fetchone()
        if attempt:
            _sync_wrongbook(conn, session, q, _attempt_dict(attempt))
    conn.commit()
    archive_session(conn, sid, pending=True)
    sync_plan_progress(conn)
    return _session_detail(conn, sid)


def delete_session(conn: sqlite3.Connection, sid: int) -> dict[str, Any]:
    if not _session_row(conn, sid):
        raise ApiError("答题记录不存在", 404)
    conn.execute("DELETE FROM quiz_sessions WHERE id=?", (sid,))
    conn.commit()
    sync_plan_progress(conn)
    return {"ok": True}


# ---------- 错题本 ----------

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
    qid = _safe_int(data.get("question_id"))
    q = conn.execute("SELECT id FROM questions WHERE id=?", (qid,)).fetchone()
    if not q:
        raise ApiError("题目不存在", 404)
    ts = now_ts()
    existing = conn.execute("SELECT * FROM wrong_book WHERE question_id=?", (qid,)).fetchone()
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
    conn.commit()
    sync_plan_progress(conn)
    return {"ok": True}


def update_wrong_book(conn: sqlite3.Connection, qid: int, data: dict[str, Any]) -> dict[str, Any]:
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
        conn.execute(f"UPDATE wrong_book SET {sets} WHERE question_id=?", list(fields.values()) + [qid])
        conn.commit()
        sync_plan_progress(conn)
    return {"ok": True}


def delete_wrong_book(conn: sqlite3.Connection, qid: int) -> dict[str, Any]:
    conn.execute("DELETE FROM wrong_book WHERE question_id=?", (qid,))
    conn.commit()
    sync_plan_progress(conn)
    return {"ok": True}


def remove_correct_wrong_book(conn: sqlite3.Connection, data: dict[str, Any]) -> dict[str, Any]:
    """把指定答题会话中答对且仍在错题本里的题目批量移出错题本。"""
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
        conn.execute(f"DELETE FROM wrong_book WHERE question_id IN ({marks})", qids)
        conn.commit()
        sync_plan_progress(conn)
    return {"ok": True, "removed": len(qids), "removed_question_ids": qids}


# ---------- 计划 ----------

def _clamp_float(value: Any, low: float, high: float, default: float) -> float:
    try:
        num = float(value)
    except (TypeError, ValueError):
        num = default
    return max(low, min(high, num))


def _chapter_hints(title: str) -> list[int]:
    text = str(title or "")
    special = [
        ("两章合并练习", [2, 11]),
        ("综合周测：程序设计语言", [2, 11]),
        ("综合周测：结构化开发", [6, 12]),
        ("P0 核心章节", [3, 4, 7, 8, 9, 10]),
        ("P0核心章节", [3, 4, 7, 8, 9, 10]),
        ("面向对象、数据库、网络", [7, 9, 10]),
        ("下午题专项", [6, 7, 8, 9]),
        ("PDC", []),
    ]
    for fragment, ids in special:
        if fragment in text:
            return ids
    ids: list[int] = []
    generic = [
        ("计算机系统", [1]), ("程序设计语言", [2]), ("数据结构", [3]),
        ("操作系统", [4]), ("软件工程", [5]), ("结构化开发", [6]),
        ("系统分析", [12]), ("系统设计", [12]), ("面向对象", [7]),
        ("算法", [8]), ("数据库", [9]), ("网络", [10]),
        ("标准化", [11]), ("知识产权", [11]),
        ("DFD", [6]), ("数据流图", [6]), ("模块结构图", [6]),
        ("ER 图", [9]), ("ER图", [9]), ("UML", [7]),
    ]
    for fragment, group in generic:
        if fragment in text:
            for cid in group:
                if cid not in ids:
                    ids.append(cid)
    return ids


def _chapter_has_kp(conn: sqlite3.Connection, chapter_id: int | None) -> bool:
    if not chapter_id:
        return False
    return conn.execute(
        "SELECT 1 FROM knowledge_points WHERE chapter_id=? AND archived=0 LIMIT 1", (chapter_id,)
    ).fetchone() is not None


def _all_chapter_ids(conn: sqlite3.Connection) -> list[int]:
    return [int(r["id"]) for r in conn.execute("SELECT id FROM chapters ORDER BY sort_order,id").fetchall()]


def _extract_question_target(text: str, default: int) -> int:
    m = re.search(r"(\d+)\s*(?:题|道)", str(text or ""))
    if not m:
        return default
    return max(1, min(200, max(default, int(m.group(1)))))


def _rule_chapters(rule: dict[str, Any]) -> list[int]:
    raw = rule.get("chapter_ids") or rule.get("chapters") or []
    if isinstance(raw, str):
        raw = [x.strip() for x in raw.replace("，", ",").split(",") if x.strip()]
    if not isinstance(raw, list):
        return []
    out: list[int] = []
    for x in raw:
        cid = _safe_int(x)
        if cid and cid not in out:
            out.append(cid)
    return out


def _infer_task_rule(conn: sqlite3.Connection, task_type: str, chapter_id: int | None, title: str,
                     description: str = "") -> dict[str, Any]:
    text = f"{title or ''}\n{description or ''}"
    if task_type == "review" and "错题回炉" in (title or "") and (
        "到期" in (title or "") or "今日到期" in (description or "")
    ):
        return {"kind": "wrong"}
    cid = _safe_int(chapter_id) or None
    hint_text = text.replace("加密算法", "加密")
    cids: list[int] = []
    if cid:
        cids.append(cid)
    for hinted in _chapter_hints(hint_text):
        if hinted not in cids:
            cids.append(hinted)
    all_ids = _all_chapter_ids(conn)
    if any(w in text for w in ("全部章节", "所有章节", "全书", "全科", "错题本回顾", "笔记索引")):
        cids = all_ids.copy()
    if any(w in text for w in ("休息调整", "调整睡眠", "考前准备", "检查证件", "调整心态", "心态")):
        return {"kind": "manual"}
    if "笔记索引" in text and task_type in ("review", "summary", "deliverable") and not any(k in text for k in ("练习", "测试", "测验", "做题", "刷题")):
        return {"kind": "notes", "chapter_ids": all_ids}
    if "画图练习" in text or "手绘" in text:
        if cids:
            return {"kind": "combo", "chapter_ids": cids, "min_questions": 5, "min_score_pct": 60.0,
                    "session_mode": "practice"}
        return {"kind": "manual"}
    paper_words = ("套卷", "整卷", "全真模拟", "综合模拟", "阶段模拟", "阶段自测", "完整真题", "限时模拟", "冲刺套卷")
    if task_type == "exam" or any(word in text for word in paper_words) or ("模拟" in text and "套" in text):
        need75 = task_type == "exam" or "75题" in text or ("上午" in text and ("模拟" in text or "套卷" in text)) or "综合模拟" in text
        minq = _extract_question_target(text, 75 if need75 else 15)
        return {
            "kind": "test", "paper_id": None, "require_paper": True,
            "chapter_ids": cids, "min_questions": minq,
            "min_score_pct": 60.0, "session_mode": "exam",
        }
    if task_type in ("study", "knowledge"):
        if cids:
            return {"kind": "combo", "chapter_ids": cids, "min_questions": 5, "min_score_pct": 60.0,
                    "session_mode": "practice"}
        return {"kind": "notes", "chapter_ids": all_ids}
    if task_type in ("practice", "quiz"):
        if not cids and any(w in text for w in ("梳理", "熟悉", "准备", "启动", "规划", "计划")):
            return {"kind": "notes", "chapter_ids": all_ids}
        if not cids:
            cids = all_ids.copy()
        need15 = "分模块" in text or "综合" in text
        need10 = task_type == "quiz" or "专项" in text or "真题" in text
        minq = _extract_question_target(text, 15 if need15 else (10 if need10 else 5))
        return {
            "kind": "test", "paper_id": None, "require_paper": False,
            "chapter_ids": cids, "min_questions": minq, "min_score_pct": 60.0,
            "session_mode": "daily" if task_type == "quiz" else "practice",
        }
    if task_type in ("review", "summary", "deliverable") and cids:
        base = 15 if len(cids) >= 3 else (10 if len(cids) == 2 else 5)
        minq = _extract_question_target(text, base)
        return {"kind": "combo", "chapter_ids": cids, "min_questions": minq, "min_score_pct": 60.0,
                "session_mode": "practice"}
    if task_type in ("review", "summary", "deliverable"):
        return {"kind": "notes", "chapter_ids": all_ids}
    hints = ("交付", "产出", "笔记", "错题", "整理", "复盘", "总结", "清单", "计划", "模板",
             "画图", "作图", "手绘", "绘制", "提纲", "速记", "补漏", "梳理", "专项", "卡片", "索引", "复习")
    if any(word in text for word in hints):
        return {"kind": "notes", "chapter_ids": all_ids}
    return {"kind": "manual"}


def _default_session_mode(task_type: str) -> str:
    if task_type == "exam":
        return "exam"
    if task_type == "quiz":
        return "daily"
    return "practice"


def _normalize_phase_criteria(raw: Any) -> dict[str, Any]:
    if isinstance(raw, str):
        raw = json_loads(raw, {}) if raw.strip() else {}
    if not isinstance(raw, dict):
        raw = {}
    return {
        "min_task_pct": int(_clamp_float(raw.get("min_task_pct", 100), 0, 100, 100)),
        "min_avg_score": round(_clamp_float(raw.get("min_avg_score", 60), 0, 100, 60), 1),
    }


def _normalize_task_rule(conn: sqlite3.Connection, raw: Any, task_type: str, chapter_id: int | None, title: str,
                         description: str = "") -> dict[str, Any]:
    if isinstance(raw, str):
        raw = json_loads(raw, {}) if raw.strip() else {}
    if not isinstance(raw, dict) or not raw.get("kind") or raw.get("kind") not in TASK_RULE_KINDS or "deliverable_required" in raw:
        return _infer_task_rule(conn, task_type, chapter_id, title, description)
    kind = str(raw.get("kind"))
    if kind in ("manual", "wrong"):
        return {"kind": kind}
    pid = _safe_int(raw.get("paper_id")) or None
    if pid and not conn.execute("SELECT 1 FROM papers WHERE id=?", (pid,)).fetchone():
        raise ApiError("关联套卷不存在", 404)
    ids = raw.get("chapter_ids") or raw.get("chapters")
    if isinstance(ids, str):
        ids = [x.strip() for x in ids.replace("，", ",").split(",") if x.strip()]
    cids: list[int] = []
    if isinstance(ids, list):
        for item in ids:
            cid = _safe_int(item)
            if cid and cid not in cids:
                cids.append(cid)
    if not cids and chapter_id:
        cids = [int(chapter_id)]
    if not cids:
        for hinted in _chapter_hints(f"{title}\n{description}".replace("加密算法", "加密")):
            if hinted not in cids:
                cids.append(hinted)
    all_ids = _all_chapter_ids(conn)
    if not cids and kind == "notes":
        cids = all_ids.copy()
    mode = str(raw.get("session_mode") or _default_session_mode(task_type))
    if mode not in ("practice", "daily", "exam"):
        mode = _default_session_mode(task_type)
    require_paper = bool(raw.get("require_paper")) and not pid
    if not cids and kind in ("test", "combo") and not require_paper:
        cids = all_ids.copy()
    return {
        "kind": kind, "paper_id": pid, "require_paper": require_paper,
        "chapter_ids": cids,
        "min_questions": int(_clamp_float(raw.get("min_questions", 10), 1, 200, 10)),
        "min_score_pct": round(_clamp_float(raw.get("min_score_pct", 60), 0, 100, 60), 1),
        "session_mode": mode,
    }


def _task_rule(conn: sqlite3.Connection, row: sqlite3.Row) -> dict[str, Any]:
    raw = json_loads(row["rule_json"], {}) if row["rule_json"] else {}
    if isinstance(raw, dict) and raw.get("kind") in TASK_RULE_KINDS and "deliverable_required" not in raw:
        return _normalize_task_rule(conn, raw, row["task_type"], row["chapter_id"], row["title"],
                                    str(row["description"] or ""))
    return _infer_task_rule(conn, row["task_type"], row["chapter_id"], row["title"], str(row["description"] or ""))


def _deliverable_for_task(conn: sqlite3.Connection, task_id: int) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM task_deliverables WHERE task_id=?", (task_id,)).fetchone()
    return dict(row) if row else None


def _mode_filter(mode: str) -> str:
    if mode == "daily":
        return "AND s.mode IN ('daily','weekly','quiz')"
    if mode == "exam":
        return "AND s.mode IN ('exam','mock','past_exam')"
    return "AND s.mode IN ('practice','custom','wrong','review')"


def _notes_requirement(conn: sqlite3.Connection, cids: list[int], row: sqlite3.Row | None = None) -> dict[str, Any]:
    rows = []
    if cids:
        marks = ",".join("?" for _ in cids)
        rows = conn.execute(
            f"SELECT id,name,sort_order,notes_completed,notes_completed_at FROM chapters WHERE id IN ({marks})",
            cids,
        ).fetchall()
        rows = sorted(rows, key=lambda r: (int(r["sort_order"] or 0), int(r["id"])))
    task_id = None
    if row is not None:
        try:
            task_id = int(row["id"])
        except (KeyError, IndexError, TypeError, ValueError):
            task_id = None
    first_cid = int(rows[0]["id"]) if rows else None
    group_href = (
        f"#/knowledge?chapter={first_cid}&task={task_id}&open=first"
        if task_id and first_cid else ""
    )
    items = [{
        "chapter_id": int(r["id"]), "name": str(r["name"] or ""),
        "completed": bool(r["notes_completed"]), "completed_at": r["notes_completed_at"],
        "href": group_href or f"#/knowledge?chapter={int(r['id'])}",
    } for r in rows]
    total = len(items)
    done = sum(1 for it in items if it["completed"])
    blocked = total == 0
    met = total > 0 and done == total
    names = "、".join(it["name"] for it in items)
    if blocked:
        text = "完成关联章节的学习笔记"
        detail = "尚未关联有效章节，请先编辑任务选择章节"
    else:
        text = f"完成学习笔记：{names}" if total <= 3 else f"完成 {total} 个章节的学习笔记"
        detail = f"已勾选 {done}/{total} 章笔记" + (f"：{names}" if total <= 3 else "")
    return {
        "code": "notes", "label": "学习笔记", "text": text,
        "met": met, "blocked": blocked, "ratio": round(done / total, 3) if total else 0.0,
        "detail": detail, "items": items, "group_href": group_href,
        "completed_count": done, "total_count": total,
    }


def _test_requirement(conn: sqlite3.Connection, rule: dict[str, Any], row: sqlite3.Row) -> tuple[dict[str, Any], dict[str, Any]]:
    target = round(_clamp_float(rule.get("min_score_pct", 60), 0, 100, 60), 1)
    minq = int(_clamp_float(rule.get("min_questions", 5), 1, 200, 5))
    planned_minq = minq
    adjusted = False
    mode = str(rule.get("session_mode") or "practice")
    pid = _safe_int(rule.get("paper_id")) or None
    cids = _rule_chapters(rule)
    if not cids and row["chapter_id"] and not rule.get("require_paper"):
        cids = [int(row["chapter_id"])]
    require_paper = bool(rule.get("require_paper")) and not pid
    available = 0
    blocked = False
    reason = ""
    auto_paper_id = pid
    best: dict[str, Any] | None = None
    try:
        min_date = str(row["task_date"] or "")
    except (KeyError, IndexError):
        min_date = ""

    def pct_of(s: sqlite3.Row) -> float:
        max_score = float(s["max_score"] or 0)
        return round(float(s["earned"] or 0) * 100 / max_score, 1) if max_score > 0 else 0.0

    if pid:
        paper = conn.execute("SELECT id FROM papers WHERE id=?", (pid,)).fetchone()
        if not paper:
            blocked, reason = True, "关联的套卷不存在"
        else:
            available = int(conn.execute(
                "SELECT COUNT(*) c FROM paper_questions pq JOIN questions q ON q.id=pq.question_id "
                "WHERE pq.paper_id=? AND q.active=1", (pid,)
            ).fetchone()["c"] or 0)
            if available > 0 and minq > available:
                minq, adjusted = available, True
            sql = (
                "SELECT s.id,s.title,s.mode,s.completed_at,s.started_at,s.total_questions,s.total_score,s.earned_score "
                "FROM quiz_sessions s WHERE s.status='completed' AND s.paper_id=?"
            )
            args: list[Any] = [pid]
            if min_date:
                sql += " AND substr(COALESCE(s.completed_at,s.started_at),1,10) >= ?"
                args.append(min_date[:10])
            rows = conn.execute(sql, args).fetchall()
            candidates = []
            for s in rows:
                max_score = float(s["total_score"] or 0)
                pct = round(float(s["earned_score"] or 0) * 100 / max_score, 1) if max_score > 0 else 0.0
                if int(s["total_questions"] or 0) >= minq:
                    candidates.append({
                        "session_id": s["id"], "title": s["title"], "matched_count": int(s["total_questions"] or 0),
                        "score_pct": pct, "completed_at": s["completed_at"] or s["started_at"], "mode": s["mode"],
                    })
            if candidates:
                best = max(candidates, key=lambda x: (x["score_pct"], x["completed_at"] or ""))
    elif require_paper:
        papers = conn.execute(
            "SELECT pq.paper_id, COUNT(*) cnt FROM paper_questions pq JOIN questions q ON q.id=pq.question_id "
            "WHERE q.active=1 GROUP BY pq.paper_id ORDER BY cnt DESC, pq.paper_id DESC"
        ).fetchall()
        available = max([int(p["cnt"]) for p in papers] or [0])
        if available > 0 and minq > available:
            minq, adjusted = available, True
        if papers and int(papers[0]["cnt"]) >= minq:
            auto_paper_id = int(papers[0]["paper_id"])
        sql = (
            "SELECT s.id,s.title,s.mode,s.completed_at,s.started_at,s.total_questions,s.total_score,s.earned_score "
            "FROM quiz_sessions s WHERE s.status='completed' AND s.paper_id IS NOT NULL"
        )
        args = []
        if min_date:
            sql += " AND substr(COALESCE(s.completed_at,s.started_at),1,10) >= ?"
            args.append(min_date[:10])
        rows = conn.execute(sql, args).fetchall()
        candidates = []
        for s in rows:
            if int(s["total_questions"] or 0) < minq:
                continue
            max_score = float(s["total_score"] or 0)
            pct = round(float(s["earned_score"] or 0) * 100 / max_score, 1) if max_score > 0 else 0.0
            candidates.append({
                "session_id": s["id"], "title": s["title"], "matched_count": int(s["total_questions"] or 0),
                "score_pct": pct, "completed_at": s["completed_at"] or s["started_at"], "mode": s["mode"],
            })
        if candidates:
            best = max(candidates, key=lambda x: (x["score_pct"], x["completed_at"] or ""))
        if available < minq:
            blocked, reason = True, f"暂无 ≥{minq} 题的套卷（现有最大 {available} 题），请先组卷或导入套卷"
    else:
        if not cids:
            blocked, reason = True, "尚未关联套卷或章节"
        else:
            marks = ",".join("?" for _ in cids)
            available = int(conn.execute(
                f"SELECT COUNT(*) c FROM questions WHERE active=1 AND chapter_id IN ({marks})", cids
            ).fetchone()["c"] or 0)
            if available == 0:
                blocked, reason = True, "关联章节暂无可用题目，请先补充题库"
                rows = []
            else:
                if minq > available:
                    minq, adjusted = available, True
                date_sql = " AND substr(COALESCE(s.completed_at,s.started_at),1,10) >= ? " if min_date else " "
                sql = (
                    "SELECT s.id,s.title,s.mode,s.completed_at,s.started_at,"
                    "COUNT(DISTINCT sq.question_id) matched_count, COALESCE(SUM(a.score),0) earned, "
                    "COALESCE(SUM(a.max_score),0) max_score "
                    "FROM quiz_sessions s JOIN session_questions sq ON sq.session_id=s.id "
                    "JOIN questions q ON q.id=sq.question_id "
                    "JOIN attempts a ON a.session_id=s.id AND a.question_id=sq.question_id "
                    "WHERE s.status='completed' AND q.chapter_id IN (" + marks + ") " + _mode_filter(mode) + date_sql +
                    "GROUP BY s.id HAVING matched_count >= ?"
                )
                args = list(cids) + ([min_date[:10]] if min_date else []) + [minq]
                rows = conn.execute(sql, tuple(args)).fetchall()
            candidates = []
            for s in rows:
                pct = pct_of(s)
                candidates.append({
                    "session_id": s["id"], "title": s["title"], "matched_count": int(s["matched_count"] or 0),
                    "score_pct": pct, "completed_at": s["completed_at"] or s["started_at"], "mode": s["mode"],
                })
            if candidates:
                best = max(candidates, key=lambda x: (x["score_pct"], x["completed_at"] or ""))
            if available < minq:
                blocked, reason = True, f"题库目前可用 {available} 题，不足 {minq} 题；请先补题或调整条件"

    met = bool(best and best["score_pct"] >= target and best["matched_count"] >= minq) and not blocked
    ratio = 1.0 if met else (min(1.0, best["score_pct"] / target) if best and target > 0 else 0.0)
    detail = ""
    if blocked:
        detail = reason + (f"；当前最佳 {best['score_pct']}%" if best else "")
    elif met:
        detail = f"已达标：{best['title']} · {best['matched_count']} 题 · 得分 {best['score_pct']}%"
    elif best:
        detail = f"当前最佳：{best['title']} · {best['matched_count']} 题 · 得分 {best['score_pct']}%（目标 ≥{target}%、≥{minq} 题）"
    else:
        detail = f"尚无已完成的达标测试（目标 ≥{target}%、≥{minq} 题）"
    text = f"完成 ≥{minq} 题且得分率 ≥{target}%"
    if adjusted:
        text += f"（题库当前可用 {minq} 题，按可用题量调整；原计划 ≥{planned_minq} 题）"
    req = {
        "code": "test", "label": "日常测试", "text": text,
        "met": met, "blocked": blocked, "ratio": ratio, "best": best,
        "detail": detail,
    }
    info = {
        "paper_id": auto_paper_id or None, "chapter_ids": cids, "min_questions": minq,
        "planned_min_questions": planned_minq, "adjusted_questions": adjusted,
        "min_score_pct": target, "session_mode": mode, "require_paper": require_paper,
        "available": available, "blocked": blocked, "reason": reason,
        "can_start": not blocked, "best": best,
    }
    return req, info


def _wrong_requirement(conn: sqlite3.Connection, row: sqlite3.Row) -> dict[str, Any]:
    """错题回炉：任务日当天及之前到期的待复习错题清空后自动达标。"""
    day = str(row["task_date"] or "").strip() or _today()
    today = _today()
    if day > today:
        due = _due_wrong_count(conn, day)
        met = False
        detail = f"任务日期 {day} 尚未到，到期错题需在当天完成"
    else:
        due = _due_wrong_count(conn, day)
        met = due == 0
        detail = (
            f"{day} 之前到期的错题已全部复习（剩余 0 题）"
            if met else f"还有 {due} 道到期错题待复习，完成后自动勾选"
        )
    return {
        "code": "wrong", "label": "到期错题回炉",
        "text": f"清空 {day} 到期的错题（复习、标记已掌握或移出均计入）",
        "met": met, "blocked": False, "ratio": 1.0 if met else 0.0,
        "detail": detail, "due_count": due, "task_date": day,
    }


def _evaluate_task_rule(conn: sqlite3.Connection, row: sqlite3.Row, rule: dict[str, Any] | None = None) -> dict[str, Any]:
    rule = rule if rule is not None else _task_rule(conn, row)
    kind = str(rule.get("kind") or "manual")
    reqs: list[dict[str, Any]] = []
    test_info: dict[str, Any] | None = None
    if kind == "notes":
        reqs.append(_notes_requirement(conn, _rule_chapters(rule), row))
    elif kind in ("test", "combo"):
        if kind == "combo":
            reqs.append(_notes_requirement(conn, _rule_chapters(rule), row))
        req, test_info = _test_requirement(conn, rule, row)
        if kind == "combo":
            req["label"] = "章节测试"
        reqs.append(req)
    elif kind == "wrong":
        reqs.append(_wrong_requirement(conn, row))
    else:
        met = row["status"] == "completed"
        reqs.append({
            "code": "manual", "label": "手动确认", "text": "确认该项任务已完成",
            "met": met, "blocked": False, "ratio": 1.0 if met else 0.0,
            "detail": "手动确认后勾选完成" if not met else "已完成",
        })
    met_count = sum(1 for r in reqs if r["met"])
    percent = round(sum(float(r.get("ratio", 0)) for r in reqs) * 100 / len(reqs), 1) if reqs else 0.0
    all_met = bool(reqs) and all(r["met"] for r in reqs)
    status = "met" if all_met else ("blocked" if any(r.get("blocked") for r in reqs) else "pending")
    label = {"met": "已达标", "pending": "进行中", "blocked": "待补充条件/题库不足"}.get(status, status)
    return {
        "rule": rule, "requirements": reqs, "met": all_met, "status": status, "label": label,
        "percent": percent, "met_count": met_count, "requirement_count": len(reqs),
        "test": test_info,
    }


def _task_links(conn: sqlite3.Connection, row: sqlite3.Row, rule: dict[str, Any], ev: dict[str, Any]) -> list[dict[str, Any]]:
    links: list[dict[str, Any]] = []
    codes = {r["code"] for r in ev["requirements"]}
    notes_req = next((r for r in ev["requirements"] if r.get("code") == "notes"), None)
    if "notes" in codes and notes_req:
        note_items = notes_req.get("items", [])
        if note_items:
            names = [str(item.get("name") or "").strip() for item in note_items]
            label = (
                f"学习笔记 · {names[0]}"
                if len(names) == 1 else f"学习笔记 · {len(names)} 章分组"
            )
            href = (
                notes_req.get("group_href")
                or note_items[0].get("href")
                or f"#/knowledge?chapter={note_items[0]['chapter_id']}"
            )
            links.append({
                "label": label, "href": href, "kind": "notes",
                "chapter_ids": [item["chapter_id"] for item in note_items],
                "chapter_id": note_items[0]["chapter_id"] if len(note_items) == 1 else None,
            })
    if "test" in codes:
        tinfo = ev.get("test") or {}
        if tinfo.get("paper_id"):
            links.append({"label": "去套卷测验", "href": f"#/papers?paper={tinfo['paper_id']}", "kind": "test"})
        elif tinfo.get("require_paper") and tinfo.get("blocked"):
            links.append({"label": "去套卷库看看", "href": "#/papers", "kind": "test"})
        else:
            cids = [int(x) for x in (tinfo.get("chapter_ids") or []) if _safe_int(x)]
            if cids:
                marks = ",".join("?" for _ in cids)
                ch_rows = {int(r["id"]): str(r["name"]) for r in conn.execute(
                    f"SELECT id,name FROM chapters WHERE id IN ({marks})", cids
                ).fetchall()}
                for cid in cids:
                    links.append({
                        "label": f"章节练习 · {ch_rows.get(cid, f'章节 {cid}')}",
                        "href": f"#/questions?chapter={cid}", "kind": "test", "chapter_id": cid,
                    })
    title_text = str(row["title"] or "")
    if str(row["task_type"] or "") == "review" or "错题回炉" in title_text or "错题复习" in title_text:
        day = _today()
        due_count = _due_wrong_count(conn, day)
        day_label = "今日" if str(row["task_date"] or "") == day else "当前"
        links.append({
            "label": f"{day_label}到期错题集 · {due_count} 题",
            "href": "#/wrong?tab=due",
            "kind": "wrong_due",
        })
    links.append({"label": "打开任务详情", "href": "#task", "kind": "detail"})
    return links


def _task_dict(conn: sqlite3.Connection, row: sqlite3.Row, rule: dict[str, Any] | None = None,
               ev: dict[str, Any] | None = None) -> dict[str, Any]:
    d = dict(row)
    if "chapter_name" not in d:
        ch = conn.execute("SELECT name FROM chapters WHERE id=?", (d.get("chapter_id"),)).fetchone()
        d["chapter_name"] = ch["name"] if ch else ""
    rule = rule if rule is not None else _task_rule(conn, row)
    if ev is None:
        ev = _evaluate_task_rule(conn, row, rule)
    d["rule"] = rule
    kind = str(rule.get("kind") or "manual")
    if kind == "manual":
        d["completed"] = d.get("status") == "completed"
        d["status"] = "completed" if d["completed"] else ("skipped" if d.get("status") == "skipped" else "pending")
    else:
        d["completed"] = ev["met"]
        d["status"] = "completed" if ev["met"] else ("skipped" if d.get("status") == "skipped" else "pending")
    d["type_label"] = TASK_TYPE_LABELS.get(d.get("task_type", ""), d.get("task_type", ""))
    d["requirements"] = ev["requirements"]
    d["rule_status"] = ev["status"]
    d["rule_label"] = ev["label"]
    d["progress"] = {"percent": ev["percent"], "met_count": ev["met_count"], "requirement_count": ev["requirement_count"]}
    d["test_info"] = ev.get("test")
    d["links"] = _task_links(conn, row, rule, ev)
    d["deliverable"] = _deliverable_for_task(conn, row["id"])
    d["note"] = ((d["deliverable"] or {}).get("content") or "")
    d["note_link"] = ((d["deliverable"] or {}).get("link") or "")
    return d


def _summarize_phase(phase: Any, tasks: list[dict[str, Any]]) -> dict[str, Any]:
    p = dict(phase)
    criteria = _normalize_phase_criteria(p.get("criteria_json"))
    total = len(tasks)
    done = sum(1 for t in tasks if t.get("status") == "completed")
    task_pct = round(done * 100 / total, 1) if total else 0.0
    test_tasks = [t for t in tasks if t.get("test_info")]
    scores = [float(t["test_info"]["best"]["score_pct"]) for t in test_tasks
              if isinstance(t.get("test_info"), dict) and t["test_info"].get("best")]
    avg = round(sum(scores) / len(scores), 1) if scores else None
    notes_map: dict[int, bool] = {}
    for t in tasks:
        for req in t.get("requirements", []):
            if req.get("code") == "notes":
                for item in req.get("items", []):
                    cid = int(item.get("chapter_id") or 0)
                    if cid:
                        notes_map[cid] = bool(item.get("completed"))
    notes_total = len(notes_map)
    notes_done = sum(1 for v in notes_map.values() if v)
    tests_ok = (not test_tasks) or (len(scores) == len(test_tasks) and avg is not None and avg >= criteria["min_avg_score"])
    gate_met = bool(total > 0 and task_pct >= criteria["min_task_pct"] and tests_ok)
    today = _today()
    start_date = str(p.get("start_date") or "")
    end_date = str(p.get("end_date") or "")
    if gate_met:
        status = "completed"
    elif end_date and today > end_date:
        status = "overdue"
    elif start_date and today >= start_date:
        status = "active"
    else:
        status = "pending"
    p["criteria"] = criteria
    p["task_count"] = total
    p["completed_count"] = done
    p["progress"] = task_pct
    p["test_count"] = len(test_tasks)
    p["test_avg"] = avg
    p["notes_total"] = notes_total
    p["notes_done"] = notes_done
    p["gate_met"] = gate_met
    p["status"] = status
    p["status_label"] = PHASE_STATUS_LABELS.get(status, status)
    p["completed_at"] = p.get("completed_at") if gate_met else None
    parts = [f"任务 {done}/{total}"]
    if notes_total:
        parts.append(f"学习笔记 {notes_done}/{notes_total} 章")
    if test_tasks:
        parts.append(f"测试均分 {'—' if avg is None else str(avg) + '%'}（目标 ≥{criteria['min_avg_score']}%）")
    p["requirement_summary"] = " · ".join(parts)
    return p


def _backfill_plan_rules(conn: sqlite3.Connection) -> None:
    changed = False
    for row in conn.execute("SELECT * FROM plan_tasks").fetchall():
        raw = json_loads(row["rule_json"], {}) if row["rule_json"] else {}
        rule = _normalize_task_rule(conn, raw, row["task_type"], row["chapter_id"], row["title"],
                                    str(row["description"] or ""))
        if rule != raw:
            conn.execute("UPDATE plan_tasks SET rule_json=? WHERE id=?", (json_dumps(rule), row["id"]))
            changed = True
    for row in conn.execute("SELECT * FROM study_phases").fetchall():
        raw = json_loads(row["criteria_json"], {}) if row["criteria_json"] else {}
        criteria = _normalize_phase_criteria(raw)
        if criteria != raw:
            conn.execute("UPDATE study_phases SET criteria_json=? WHERE id=?", (json_dumps(criteria), row["id"]))
            changed = True
    if changed:
        conn.commit()


def sync_plan_progress(conn: sqlite3.Connection, plan_id: int | None = None) -> int:
    """按任务规则自动勾选任务，并刷新阶段状态。无需用户手动维护，可幂等重复调用。"""
    _backfill_plan_rules(conn)
    where = "WHERE plan_id=?" if plan_id is not None else ""
    params: list[Any] = [plan_id] if plan_id is not None else []
    changed = 0
    for t in conn.execute(f"SELECT * FROM plan_tasks {where}", params).fetchall():
        rule = _task_rule(conn, t)
        if rule.get("kind") == "manual":
            continue
        ev = _evaluate_task_rule(conn, t, rule)
        desired = "completed" if ev["met"] else ("pending" if t["status"] == "completed" else t["status"])
        if desired != t["status"]:
            ts = now_ts()
            conn.execute(
                "UPDATE plan_tasks SET status=?, completed_at=?, updated_at=? WHERE id=?",
                (desired, ts if desired == "completed" else None, ts, t["id"]),
            )
            changed += 1
    plan_rows = conn.execute(
        f"SELECT * FROM study_plans {'WHERE id=?' if plan_id is not None else ''}", params
    ).fetchall()
    for pl in plan_rows:
        phases = conn.execute(
            "SELECT * FROM study_phases WHERE plan_id=? ORDER BY sort_order,id", (pl["id"],)
        ).fetchall()
        for ph in phases:
            trows = conn.execute(
                "SELECT t.*, c.name AS chapter_name FROM plan_tasks t LEFT JOIN chapters c ON c.id=t.chapter_id WHERE t.phase_id=?",
                (ph["id"],),
            ).fetchall()
            tdicts = [_task_dict(conn, tr) for tr in trows]
            summary = _summarize_phase(ph, tdicts)
            new_criteria = json_dumps(summary["criteria"])
            new_completed = (ph["completed_at"] or now_ts()) if summary["gate_met"] else None
            if (ph["status"] != summary["status"] or (ph["criteria_json"] or "") != new_criteria
                    or (ph["completed_at"] or None) != new_completed):
                conn.execute(
                    "UPDATE study_phases SET status=?, criteria_json=?, completed_at=? WHERE id=?",
                    (summary["status"], new_criteria, new_completed, ph["id"]),
                )
                changed += 1
        # 阶段门禁全部通过后，计划自动判定完成；若后续取消勾选/成绩不再达标则自动回到进行中
        if phases:
            phase_statuses = [r["status"] for r in conn.execute(
                "SELECT status FROM study_phases WHERE plan_id=?", (pl["id"],)
            ).fetchall()]
            plan_done = bool(phase_statuses) and all(s == "completed" for s in phase_statuses)
        else:
            total = int(conn.execute("SELECT COUNT(*) c FROM plan_tasks WHERE plan_id=?", (pl["id"],)).fetchone()["c"] or 0)
            done = int(conn.execute(
                "SELECT COUNT(*) c FROM plan_tasks WHERE plan_id=? AND status='completed'", (pl["id"],)
            ).fetchone()["c"] or 0)
            plan_done = total > 0 and done == total
        new_plan_status = pl["status"]
        if plan_done:
            new_plan_status = "completed"
        elif pl["status"] == "completed":
            new_plan_status = "active"
        if new_plan_status != pl["status"]:
            conn.execute("UPDATE study_plans SET status=?, updated_at=? WHERE id=?",
                         (new_plan_status, now_ts(), pl["id"]))
            changed += 1
    if changed:
        conn.commit()
    return changed


def _plan_dict(conn: sqlite3.Connection, row: sqlite3.Row) -> dict[str, Any]:
    d = dict(row)
    phases = [dict(p) for p in conn.execute("SELECT * FROM study_phases WHERE plan_id=? ORDER BY sort_order,id", (d["id"],))]
    tasks_rows = conn.execute(
        "SELECT t.*, c.name AS chapter_name FROM plan_tasks t LEFT JOIN chapters c ON c.id=t.chapter_id WHERE t.plan_id=? "
        "ORDER BY t.task_date, t.sort_order, t.id", (d["id"],)
    ).fetchall()
    tasks = [_task_dict(conn, t) for t in tasks_rows]
    for p in phases:
        p["tasks"] = [t for t in tasks if t["phase_id"] == p["id"]]
        p.update(_summarize_phase(p, p["tasks"]))
    d["phases"] = phases
    d["tasks"] = tasks
    d["task_count"] = len(tasks)
    d["completed_count"] = sum(1 for t in tasks if t["status"] == "completed")
    d["progress"] = round(d["completed_count"] * 100 / len(tasks), 1) if tasks else 0
    return d


def list_plans(conn: sqlite3.Connection, params: dict[str, Any]) -> dict[str, Any]:
    sync_plan_progress(conn)
    where = ["1=1"]
    args: list[Any] = []
    if params.get("status"):
        where.append("status=?")
        args.append(params["status"])
    rows = conn.execute(f"SELECT * FROM study_plans WHERE {' AND '.join(where)} ORDER BY start_date DESC, id DESC", args).fetchall()
    plans = [_plan_dict(conn, r) for r in rows]
    return {"items": plans, "total": len(plans)}


def get_plan(conn: sqlite3.Connection, plan_id: int) -> dict[str, Any]:
    sync_plan_progress(conn, plan_id)
    row = conn.execute("SELECT * FROM study_plans WHERE id=?", (plan_id,)).fetchone()
    if not row:
        raise ApiError("计划不存在", 404)
    return _plan_dict(conn, row)


def create_plan(conn: sqlite3.Connection, data: dict[str, Any]) -> dict[str, Any]:
    title = str(data.get("title") or "").strip()
    if not title:
        raise ApiError("计划标题不能为空")
    start_date = data.get("start_date") or _today()
    end_date = data.get("end_date") or start_date
    if not _parse_date(start_date) or not _parse_date(end_date):
        raise ApiError("日期格式应为 YYYY-MM-DD")
    if str(start_date) > str(end_date):
        raise ApiError("结束日期不能早于开始日期")
    ts = now_ts()
    uid = str(data.get("uid") or f"plan-user:{uuid.uuid4().hex[:12]}")
    cur = conn.execute(
        "INSERT INTO study_plans(uid,title,description,start_date,end_date,status,source,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?)",
        (uid, title, str(data.get("description") or ""), str(start_date), str(end_date), str(data.get("status") or "active"),
         str(data.get("source") or "manual"), ts, ts),
    )
    plan_id = cur.lastrowid
    for pi, phase in enumerate(data.get("phases") or [], start=1):
        criteria = json_dumps(_normalize_phase_criteria(phase.get("criteria")))
        pcur = conn.execute(
            "INSERT INTO study_phases(plan_id,uid,name,start_date,end_date,goal,sort_order,status,criteria_json) VALUES(?,?,?,?,?,?,?,?,?)",
            (plan_id, f"{uid}:phase:{pi}:{uuid.uuid4().hex[:6]}", str(phase.get("name") or f"阶段 {pi}"),
             str(phase.get("start_date") or start_date), str(phase.get("end_date") or end_date), str(phase.get("goal") or ""), pi,
             "pending", criteria),
        )
        phase_id = pcur.lastrowid
        for ti, task in enumerate(phase.get("tasks") or [], start=1):
            _insert_task(conn, plan_id, phase_id, task, ti)
    for ti, task in enumerate(data.get("tasks") or [], start=len(data.get("phases") or []) + 1):
        _insert_task(conn, plan_id, _safe_int(task.get("phase_id")) or None, task, ti)
    conn.commit()
    return get_plan(conn, plan_id)


def _insert_task(conn: sqlite3.Connection, plan_id: int, phase_id: int | None, task: dict[str, Any], sort_order: int) -> int:
    title = str(task.get("title") or "").strip()
    if not title:
        raise ApiError("任务标题不能为空")
    task_date = str(task.get("task_date") or task.get("due_date") or _today())
    if not _parse_date(task_date):
        raise ApiError("任务日期格式应为 YYYY-MM-DD")
    ts = now_ts()
    due = str(task.get("due_date") or task_date)
    task_type = str(task.get("task_type") or "study")
    chapter_id = _safe_int(task.get("chapter_id")) or None
    rule = _normalize_task_rule(conn, task.get("rule"), task_type, chapter_id, title, str(task.get("description") or ""))
    cur = conn.execute(
        "INSERT INTO plan_tasks(plan_id,phase_id,uid,title,description,task_date,due_date,task_type,chapter_id,priority,"
        "estimated_minutes,status,sort_order,source,created_at,updated_at,rule_json) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (plan_id, phase_id, str(task.get("uid") or f"task-user:{uuid.uuid4().hex[:12]}"), title, str(task.get("description") or ""),
         task_date, due, task_type, chapter_id,
         str(task.get("priority") or "normal"), _safe_int(task.get("estimated_minutes"), 0), str(task.get("status") or "pending"),
         sort_order, str(task.get("source") or "manual"), ts, ts, json_dumps(rule)),
    )
    return cur.lastrowid


def update_plan(conn: sqlite3.Connection, plan_id: int, data: dict[str, Any]) -> dict[str, Any]:
    get_plan(conn, plan_id)
    fields: dict[str, Any] = {}
    for key in ("title", "description", "start_date", "end_date"):
        if key in data:
            fields[key] = str(data[key] or "")
    if "status" in data:
        if data["status"] not in PLAN_STATUSES:
            raise ApiError("无效的计划状态")
        fields["status"] = data["status"]
    if "start_date" in fields and not _parse_date(fields["start_date"]):
        raise ApiError("日期格式应为 YYYY-MM-DD")
    if "end_date" in fields and not _parse_date(fields["end_date"]):
        raise ApiError("日期格式应为 YYYY-MM-DD")
    if fields:
        fields["updated_at"] = now_ts()
        sets = ", ".join(f"{k}=?" for k in fields)
        conn.execute(f"UPDATE study_plans SET {sets} WHERE id=?", list(fields.values()) + [plan_id])
        conn.commit()
    return get_plan(conn, plan_id)


def delete_plan(conn: sqlite3.Connection, plan_id: int) -> dict[str, Any]:
    get_plan(conn, plan_id)
    conn.execute("DELETE FROM study_plans WHERE id=?", (plan_id,))
    conn.commit()
    return {"ok": True}


def add_task(conn: sqlite3.Connection, plan_id: int, data: dict[str, Any]) -> dict[str, Any]:
    get_plan(conn, plan_id)
    phase_id = _safe_int(data.get("phase_id")) or None
    if phase_id and not conn.execute("SELECT 1 FROM study_phases WHERE id=? AND plan_id=?", (phase_id, plan_id)).fetchone():
        raise ApiError("阶段不属于该计划")
    max_order = conn.execute("SELECT COALESCE(MAX(sort_order),0) m FROM plan_tasks WHERE plan_id=?", (plan_id,)).fetchone()["m"]
    _insert_task(conn, plan_id, phase_id, data, max_order + 1)
    conn.commit()
    return get_plan(conn, plan_id)


def update_task(conn: sqlite3.Connection, task_id: int, data: dict[str, Any]) -> dict[str, Any]:
    row = conn.execute("SELECT * FROM plan_tasks WHERE id=?", (task_id,)).fetchone()
    if not row:
        raise ApiError("任务不存在", 404)
    sync_plan_progress(conn, row["plan_id"])
    row = conn.execute("SELECT * FROM plan_tasks WHERE id=?", (task_id,)).fetchone()
    fields: dict[str, Any] = {}
    for key in ("title", "description", "task_date", "due_date", "task_type", "priority"):
        if key in data:
            fields[key] = str(data[key] or "")
    if "title" in fields and not fields["title"].strip():
        raise ApiError("任务标题不能为空")
    if "task_date" in fields and not _parse_date(fields["task_date"]):
        raise ApiError("任务日期格式应为 YYYY-MM-DD")
    if "due_date" in fields and fields["due_date"] and not _parse_date(fields["due_date"]):
        raise ApiError("截止日期格式应为 YYYY-MM-DD")
    for key in ("chapter_id", "phase_id", "estimated_minutes"):
        if key in data:
            val = _safe_int(data[key])
            fields[key] = (val or 0) if key == "estimated_minutes" else (val or None)
    if fields.get("phase_id"):
        if not conn.execute("SELECT 1 FROM study_phases WHERE id=? AND plan_id=?", (fields["phase_id"], row["plan_id"])).fetchone():
            raise ApiError("阶段不属于该计划")
    proposed = dict(row)
    proposed.update(fields)
    if "rule" in data or any(k in data for k in ("title", "task_type", "chapter_id")):
        raw_rule = data.get("rule") if "rule" in data and data["rule"] is not None else (
            json_loads(row["rule_json"], {}) if row["rule_json"] else {}
        )
        new_rule = _normalize_task_rule(
            conn, raw_rule, str(proposed.get("task_type") or "study"),
            _safe_int(proposed.get("chapter_id")) or None, str(proposed.get("title") or ""),
            str(proposed.get("description") or ""),
        )
        fields["rule_json"] = json_dumps(new_rule)
    else:
        new_rule = _task_rule(conn, row)
    want = None
    if data.get("completed") is True:
        want = "completed"
    elif data.get("completed") is False:
        want = "pending"
    elif "status" in data:
        want = str(data["status"] or "")
    if want is not None:
        if want not in TASK_STATUSES:
            raise ApiError("无效的任务状态")
        if want == "completed" and new_rule.get("kind") in TASK_AUTO_KINDS:
            ev = _evaluate_task_rule(conn, proposed, new_rule)
            if not ev["met"]:
                detail = "；".join(r["detail"] for r in ev["requirements"] if not r["met"])
                raise ApiError("该任务由达标条件自动完成，当前尚未达标" + (f"：{detail}" if detail else ""))
        fields["status"] = want
        fields["completed_at"] = now_ts() if want == "completed" else None
    if fields:
        fields["updated_at"] = now_ts()
        sets = ", ".join(f"{k}=?" for k in fields)
        conn.execute(f"UPDATE plan_tasks SET {sets} WHERE id=?", list(fields.values()) + [task_id])
        conn.commit()
    sync_plan_progress(conn, row["plan_id"])
    return get_task(conn, task_id)


def get_task(conn: sqlite3.Connection, task_id: int) -> dict[str, Any]:
    row = conn.execute(
        "SELECT t.*, c.name AS chapter_name FROM plan_tasks t LEFT JOIN chapters c ON c.id=t.chapter_id WHERE t.id=?", (task_id,)
    ).fetchone()
    if not row:
        raise ApiError("任务不存在", 404)
    sync_plan_progress(conn, row["plan_id"])
    row = conn.execute(
        "SELECT t.*, c.name AS chapter_name FROM plan_tasks t LEFT JOIN chapters c ON c.id=t.chapter_id WHERE t.id=?", (task_id,)
    ).fetchone()
    d = _task_dict(conn, row)
    d["chapter_name"] = d.get("chapter_name") or ""
    return d


def delete_task(conn: sqlite3.Connection, task_id: int) -> dict[str, Any]:
    row = conn.execute("SELECT plan_id FROM plan_tasks WHERE id=?", (task_id,)).fetchone()
    if not row:
        raise ApiError("任务不存在", 404)
    conn.execute("DELETE FROM plan_tasks WHERE id=?", (task_id,))
    conn.commit()
    sync_plan_progress(conn, row["plan_id"])
    return {"ok": True}


def add_phase(conn: sqlite3.Connection, plan_id: int, data: dict[str, Any]) -> dict[str, Any]:
    get_plan(conn, plan_id)
    name = str(data.get("name") or "").strip()
    if not name:
        raise ApiError("阶段名称不能为空")
    start_date = str(data.get("start_date") or _today())
    end_date = str(data.get("end_date") or start_date)
    max_order = conn.execute("SELECT COALESCE(MAX(sort_order),0) m FROM study_phases WHERE plan_id=?", (plan_id,)).fetchone()["m"]
    criteria = json_dumps(_normalize_phase_criteria(data.get("criteria")))
    conn.execute(
        "INSERT INTO study_phases(plan_id,uid,name,start_date,end_date,goal,sort_order,status,criteria_json) VALUES(?,?,?,?,?,?,?,?,?)",
        (plan_id, f"phase-user:{uuid.uuid4().hex[:12]}", name, start_date, end_date, str(data.get("goal") or ""), max_order + 1, "pending", criteria),
    )
    conn.commit()
    return get_plan(conn, plan_id)


def update_phase(conn: sqlite3.Connection, phase_id: int, data: dict[str, Any]) -> dict[str, Any]:
    row = conn.execute("SELECT * FROM study_phases WHERE id=?", (phase_id,)).fetchone()
    if not row:
        raise ApiError("阶段不存在", 404)
    fields: dict[str, Any] = {}
    for key in ("name", "start_date", "end_date", "goal"):
        if key in data:
            fields[key] = str(data[key] or "")
    if "criteria" in data:
        fields["criteria_json"] = json_dumps(_normalize_phase_criteria(data["criteria"]))
    if fields:
        sets = ", ".join(f"{k}=?" for k in fields)
        conn.execute(f"UPDATE study_phases SET {sets} WHERE id=?", list(fields.values()) + [phase_id])
        conn.commit()
        sync_plan_progress(conn, row["plan_id"])
    return get_plan(conn, row["plan_id"])


def delete_phase(conn: sqlite3.Connection, phase_id: int) -> dict[str, Any]:
    row = conn.execute("SELECT plan_id FROM study_phases WHERE id=?", (phase_id,)).fetchone()
    if not row:
        raise ApiError("阶段不存在", 404)
    conn.execute("DELETE FROM study_phases WHERE id=?", (phase_id,))
    conn.commit()
    sync_plan_progress(conn, row["plan_id"])
    return {"ok": True}


def save_task_deliverable(conn: sqlite3.Connection, task_id: int, data: dict[str, Any]) -> dict[str, Any]:
    row = conn.execute("SELECT id,plan_id FROM plan_tasks WHERE id=?", (task_id,)).fetchone()
    if not row:
        raise ApiError("任务不存在", 404)
    content = str(data.get("content") or "").strip()
    link = str(data.get("link") or "").strip()
    if len(content) > 20000:
        raise ApiError("备注内容过长（最多 20000 字）")
    if len(link) > 2000:
        raise ApiError("链接过长")
    ts = now_ts()
    existing = conn.execute("SELECT id FROM task_deliverables WHERE task_id=?", (task_id,)).fetchone()
    if not content and not link:
        if existing:
            conn.execute("DELETE FROM task_deliverables WHERE task_id=?", (task_id,))
    elif existing:
        conn.execute(
            "UPDATE task_deliverables SET content=?,link=?,updated_at=? WHERE task_id=?",
            (content, link, ts, task_id),
        )
    else:
        conn.execute(
            "INSERT INTO task_deliverables(task_id,content,link,created_at,updated_at) VALUES(?,?,?,?,?)",
            (task_id, content, link, ts, ts),
        )
    conn.commit()
    sync_plan_progress(conn, row["plan_id"])
    return get_task(conn, task_id)


def start_task_test(conn: sqlite3.Connection, task_id: int, data: dict[str, Any] | None = None) -> dict[str, Any]:
    row = conn.execute("SELECT * FROM plan_tasks WHERE id=?", (task_id,)).fetchone()
    if not row:
        raise ApiError("任务不存在", 404)
    data = data if isinstance(data, dict) else {}
    sync_plan_progress(conn, row["plan_id"])
    row = conn.execute("SELECT * FROM plan_tasks WHERE id=?", (task_id,)).fetchone()
    rule = _task_rule(conn, row)
    if rule.get("kind") not in ("test", "combo"):
        raise ApiError("该任务不是测试任务")
    ev = _evaluate_task_rule(conn, row, rule)
    info = ev.get("test") or {}
    if info.get("blocked"):
        raise ApiError("暂不能开始测试：" + (info.get("reason") or "请先完善任务条件"))
    payload: dict[str, Any] = {"title": f"任务：{row['title']}", "task_id": row["id"], "order": "random"}
    pid = info.get("paper_id")
    if pid:
        payload["paper_id"] = pid
    else:
        cids = [int(x) for x in (info.get("chapter_ids") or []) if _safe_int(x)]
        if not cids and row["chapter_id"]:
            cids = [int(row["chapter_id"])]
        if not cids:
            raise ApiError("请先为任务设置套卷或章节范围")
        focus_cid = _safe_int(data.get("chapter_id")) or None
        if focus_cid and focus_cid in cids:
            cids = [focus_cid]
        payload["mode"] = rule.get("session_mode") or "practice"
        payload["count"] = int(info.get("min_questions") or rule.get("min_questions") or 5)
        payload["chapter_ids"] = cids
    return create_session(conn, payload)


# ---------- 设置 / AI 路由 / 统计 / 仪表盘 ----------

AI_RETRIEVAL_MODES = {"auto", "tools", "off"}
AI_THINKING_MODES = {"auto", "on", "off"}


def _ai_env_key() -> str:
    return str(os.environ.get("STUDY_AI_API_KEY") or os.environ.get("DEEPSEEK_API_KEY") or "").strip()


def _ai_host(base_url: str) -> str:
    try:
        return (urlsplit(str(base_url or "")).hostname or "").lower()
    except ValueError:
        return ""


def _ai_host_is_local(base_url: str) -> bool:
    # 本机 OpenAI 兼容服务（如 Ollama / vLLM）允许不配置 API Key。
    return _ai_host(base_url) in {"localhost", "127.0.0.1", "::1"}


def _derive_ai_route_name(base_url: str, model: str) -> str:
    model = str(model or "").strip() or AI_DEFAULT_MODEL
    host = _ai_host(base_url)
    if host in {"localhost", "127.0.0.1", "::1"}:
        name = f"本机 · {model}"
    elif host:
        name = f"{host} · {model}"
    else:
        name = model
    return name[:80]


def _ai_routes_table_sql() -> str:
    return """
    CREATE TABLE IF NOT EXISTS ai_routes (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL,
        base_url TEXT NOT NULL DEFAULT '',
        model TEXT NOT NULL DEFAULT '',
        api_key TEXT NOT NULL DEFAULT '',
        temperature REAL NOT NULL DEFAULT 0.3,
        max_tokens INTEGER NOT NULL DEFAULT 2000,
        retrieval_mode TEXT NOT NULL DEFAULT 'auto',
        thinking_mode TEXT NOT NULL DEFAULT 'auto',
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )
    """


def _mirror_ai_route(conn: sqlite3.Connection, route: Any) -> None:
    """把当前生效路由同步回 settings 旧字段，兼容导出与旧客户端读取。密钥只存 ai_routes。"""
    row = dict(route)
    values = {
        "ai_base_url": str(row.get("base_url") or AI_DEFAULT_BASE_URL),
        "ai_model": str(row.get("model") or AI_DEFAULT_MODEL),
        "ai_temperature": str(row.get("temperature", AI_DEFAULT_TEMPERATURE)),
        "ai_max_tokens": str(row.get("max_tokens", AI_DEFAULT_MAX_TOKENS)),
        "ai_retrieval_mode": str(row.get("retrieval_mode") or "auto"),
        "ai_thinking_mode": str(row.get("thinking_mode") or "auto"),
        "ai_active_route_id": str(row.get("id") or ""),
    }
    for key, value in values.items():
        conn.execute(
            "INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, value),
        )
    # 密钥只保存在 ai_routes.api_key，不再写入公共 settings。
    conn.execute("DELETE FROM settings WHERE key='ai_api_key'")


def _ai_routes_ready(conn: sqlite3.Connection) -> None:
    """确保多路由表存在，并把旧版单份 settings 配置自动迁移成默认路由。"""
    conn.execute(_ai_routes_table_sql())
    conn.execute("CREATE INDEX IF NOT EXISTS idx_ai_routes_name ON ai_routes(name)")
    route_cols = {r["name"] for r in conn.execute("PRAGMA table_info(ai_routes)").fetchall()}
    if "thinking_mode" not in route_cols:
        conn.execute("ALTER TABLE ai_routes ADD COLUMN thinking_mode TEXT NOT NULL DEFAULT 'auto'")
    first = conn.execute("SELECT id FROM ai_routes ORDER BY id LIMIT 1").fetchone()
    if first is None:
        stored = {
            r["key"]: r["value"]
            for r in conn.execute("SELECT key,value FROM settings WHERE key LIKE 'ai_%'").fetchall()
        }
        base = str(stored.get("ai_base_url") or AI_DEFAULT_BASE_URL).strip().rstrip("/")
        if not base.lower().startswith(("http://", "https://")):
            base = AI_DEFAULT_BASE_URL
        model = str(stored.get("ai_model") or AI_DEFAULT_MODEL).strip() or AI_DEFAULT_MODEL
        key = str(stored.get("ai_api_key") or "").strip()
        try:
            temperature = float(stored.get("ai_temperature", AI_DEFAULT_TEMPERATURE))
        except (TypeError, ValueError):
            temperature = AI_DEFAULT_TEMPERATURE
        if not (0 <= temperature <= 1.5):
            temperature = AI_DEFAULT_TEMPERATURE
        try:
            max_tokens = int(stored.get("ai_max_tokens", AI_DEFAULT_MAX_TOKENS))
        except (TypeError, ValueError):
            max_tokens = AI_DEFAULT_MAX_TOKENS
        if not (64 <= max_tokens <= 8192):
            max_tokens = AI_DEFAULT_MAX_TOKENS
        mode = str(stored.get("ai_retrieval_mode") or "auto").strip()
        if mode not in AI_RETRIEVAL_MODES:
            mode = "auto"
        thinking_mode = str(stored.get("ai_thinking_mode") or "auto").strip()
        if thinking_mode not in AI_THINKING_MODES:
            thinking_mode = "auto"
        ts = now_ts()
        cur = conn.execute(
            "INSERT INTO ai_routes(name,base_url,model,api_key,temperature,max_tokens,retrieval_mode,thinking_mode,created_at,updated_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?)",
            (_derive_ai_route_name(base, model), base, model, key, temperature, max_tokens, mode, thinking_mode, ts, ts),
        )
        rid = int(cur.lastrowid)
        conn.execute(
            "INSERT INTO settings(key,value) VALUES('ai_active_route_id',?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (str(rid),),
        )
        _mirror_ai_route(conn, conn.execute("SELECT * FROM ai_routes WHERE id=?", (rid,)).fetchone())
        conn.commit()
        return
    active_raw = conn.execute("SELECT value FROM settings WHERE key='ai_active_route_id'").fetchone()
    active_row = None
    if active_raw is not None:
        try:
            active_row = conn.execute("SELECT id FROM ai_routes WHERE id=?", (int(active_raw["value"]),)).fetchone()
        except (TypeError, ValueError):
            active_row = None
    if active_row is None:
        conn.execute(
            "INSERT INTO settings(key,value) VALUES('ai_active_route_id',?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (str(first["id"]),),
        )
        conn.commit()


def _active_ai_route_row(conn: sqlite3.Connection) -> sqlite3.Row:
    _ai_routes_ready(conn)
    raw = conn.execute("SELECT value FROM settings WHERE key='ai_active_route_id'").fetchone()
    row = None
    if raw is not None:
        try:
            row = conn.execute("SELECT * FROM ai_routes WHERE id=?", (int(raw["value"]),)).fetchone()
        except (TypeError, ValueError):
            row = None
    if row is None:
        row = conn.execute("SELECT * FROM ai_routes ORDER BY id LIMIT 1").fetchone()
        if row is None:
            _ai_routes_ready(conn)
            row = conn.execute("SELECT * FROM ai_routes ORDER BY id LIMIT 1").fetchone()
        if row is not None:
            conn.execute(
                "INSERT INTO settings(key,value) VALUES('ai_active_route_id',?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (str(row["id"]),),
            )
            conn.commit()
    if row is None:
        raise ApiError("尚未配置 AI 路由")
    return row


def get_ai_route_config(conn: sqlite3.Connection, route_id: Any = None) -> dict[str, Any]:
    """内部使用：返回路由完整配置（包含明文密钥），不要直接把返回值暴露给 HTTP。"""
    if route_id is None:
        return dict(_active_ai_route_row(conn))
    try:
        rid = int(route_id)
    except (TypeError, ValueError) as exc:
        raise ApiError("无效的 AI 路由编号") from exc
    _ai_routes_ready(conn)
    row = conn.execute("SELECT * FROM ai_routes WHERE id=?", (rid,)).fetchone()
    if row is None:
        raise ApiError("AI 路由不存在", 404)
    return dict(row)


def _public_ai_route(row: Any, active_id: int) -> dict[str, Any]:
    route = dict(row)
    env_key = _ai_env_key()
    saved_key = str(route.get("api_key") or "").strip()
    key_set = bool(env_key or saved_key)
    key_source = "env" if env_key else ("db" if saved_key else "")
    base = str(route.get("base_url") or "")
    configured = bool(base and str(route.get("model") or "").strip() and (key_set or _ai_host_is_local(base)))
    return {
        "id": int(route["id"]),
        "name": route.get("name") or "",
        "base_url": base,
        "model": route.get("model") or "",
        "temperature": route.get("temperature", AI_DEFAULT_TEMPERATURE),
        "max_tokens": route.get("max_tokens", AI_DEFAULT_MAX_TOKENS),
        "retrieval_mode": route.get("retrieval_mode") or "auto",
        "thinking_mode": route.get("thinking_mode") or "auto",
        "is_active": int(route["id"]) == int(active_id),
        "api_key_set": key_set,
        "api_key_source": key_source,
        "configured": configured,
        "created_at": route.get("created_at") or "",
        "updated_at": route.get("updated_at") or "",
    }


def list_ai_routes(conn: sqlite3.Connection) -> dict[str, Any]:
    _ai_routes_ready(conn)
    active = _active_ai_route_row(conn)
    active_id = int(active["id"])
    rows = conn.execute("SELECT * FROM ai_routes ORDER BY id").fetchall()
    items = [_public_ai_route(row, active_id) for row in rows]
    return {
        "items": items,
        "total": len(items),
        "active_id": active_id,
        "active_route_id": active_id,
        "active_route_name": active["name"],
    }


def _validate_ai_route_data(data: dict[str, Any], existing: dict[str, Any] | None = None) -> dict[str, Any]:
    data = data if isinstance(data, dict) else {}
    is_new = existing is None
    ex = existing or {}

    def pick(*keys: str) -> Any:
        for k in keys:
            if k in data:
                return data[k]
        return None

    name_raw = pick("name", "ai_route_name")
    if name_raw is None:
        name = str(ex.get("name") or "").strip()
    else:
        name = str(name_raw or "").strip()
    if len(name) > 80:
        raise ApiError("路由名称过长（最多 80 字）")

    base_raw = pick("base_url", "ai_base_url")
    if base_raw is None:
        base = str(ex.get("base_url") or "").strip()
    else:
        base = str(base_raw or "").strip()
    if not base:
        base = AI_DEFAULT_BASE_URL
    if not base.lower().startswith(("http://", "https://")):
        raise ApiError("AI 服务地址需以 http:// 或 https:// 开头")
    base = base.rstrip("/")

    model_raw = pick("model", "ai_model")
    if model_raw is None:
        model = str(ex.get("model") or "").strip()
        if is_new and not model:
            raise ApiError("AI 模型名称不能为空")
    else:
        model = str(model_raw or "").strip()
        if not model:
            raise ApiError("AI 模型名称不能为空")
    if len(model) > 160:
        raise ApiError("AI 模型名称过长")

    temp_raw = pick("temperature", "ai_temperature")
    if temp_raw is None:
        try:
            temperature = float(ex.get("temperature", AI_DEFAULT_TEMPERATURE))
        except (TypeError, ValueError):
            temperature = AI_DEFAULT_TEMPERATURE
    else:
        try:
            temperature = float(str(temp_raw).strip() or AI_DEFAULT_TEMPERATURE)
        except (TypeError, ValueError) as exc:
            raise ApiError("回答温度应为数字") from exc
    if not (0 <= temperature <= 1.5):
        raise ApiError("回答温度应在 0 到 1.5 之间")

    tokens_raw = pick("max_tokens", "ai_max_tokens")
    if tokens_raw is None:
        try:
            max_tokens = int(ex.get("max_tokens", AI_DEFAULT_MAX_TOKENS))
        except (TypeError, ValueError):
            max_tokens = AI_DEFAULT_MAX_TOKENS
    else:
        text = str(tokens_raw).strip()
        if not text.isdigit():
            raise ApiError("最大输出 tokens 应为 64 到 8192 的整数")
        max_tokens = int(text)
    if not (64 <= max_tokens <= 8192):
        raise ApiError("最大输出 tokens 应为 64 到 8192 的整数")

    mode_raw = pick("retrieval_mode", "ai_retrieval_mode")
    if mode_raw is None:
        mode = str(ex.get("retrieval_mode") or "auto").strip()
    else:
        mode = str(mode_raw or "auto").strip()
    if mode not in AI_RETRIEVAL_MODES:
        raise ApiError("知识库检索模式不支持")

    thinking_raw = pick("thinking_mode", "ai_thinking_mode")
    if thinking_raw is None:
        thinking_mode = str(ex.get("thinking_mode") or "auto").strip()
    else:
        thinking_mode = str(thinking_raw or "auto").strip()
    if thinking_mode not in AI_THINKING_MODES:
        raise ApiError("深度思考模式不支持")

    api_key = str(ex.get("api_key") or "")
    if data.get("clear_api_key") or data.get("ai_api_key_clear"):
        api_key = ""
    key_raw = pick("api_key", "ai_api_key")
    if key_raw is not None:
        key_value = str(key_raw or "").strip()
        if key_value:
            if len(key_value) > 512:
                raise ApiError("API Key 过长")
            api_key = key_value

    if not name:
        name = _derive_ai_route_name(base, model)
    if len(name) > 80:
        name = name[:80]
    return {
        "name": name,
        "base_url": base,
        "model": model,
        "api_key": api_key,
        "temperature": temperature,
        "max_tokens": max_tokens,
        "retrieval_mode": mode,
        "thinking_mode": thinking_mode,
    }


def _check_ai_route_name(conn: sqlite3.Connection, name: str, exclude_id: int | None = None) -> None:
    row = conn.execute(
        "SELECT id FROM ai_routes WHERE lower(name)=lower(?) AND id<>?",
        (name, int(exclude_id or 0)),
    ).fetchone()
    if row is not None:
        raise ApiError("路由名称已存在，请换一个名称")


def create_ai_route(conn: sqlite3.Connection, data: dict[str, Any] | None) -> dict[str, Any]:
    data = data if isinstance(data, dict) else {}
    _ai_routes_ready(conn)
    fields = _validate_ai_route_data(data)
    _check_ai_route_name(conn, fields["name"])
    ts = now_ts()
    cur = conn.execute(
        "INSERT INTO ai_routes(name,base_url,model,api_key,temperature,max_tokens,retrieval_mode,thinking_mode,created_at,updated_at) "
        "VALUES(?,?,?,?,?,?,?,?,?,?)",
        (
            fields["name"], fields["base_url"], fields["model"], fields["api_key"],
            fields["temperature"], fields["max_tokens"], fields["retrieval_mode"], fields["thinking_mode"], ts, ts,
        ),
    )
    rid = int(cur.lastrowid)
    activate = bool(data.get("activate", data.get("is_active", False)))
    if activate:
        conn.execute(
            "INSERT INTO settings(key,value) VALUES('ai_active_route_id',?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (str(rid),),
        )
        row = conn.execute("SELECT * FROM ai_routes WHERE id=?", (rid,)).fetchone()
        _mirror_ai_route(conn, row)
    conn.commit()
    payload = list_ai_routes(conn)
    row = conn.execute("SELECT * FROM ai_routes WHERE id=?", (rid,)).fetchone()
    return {**payload, "ok": True, "route": _public_ai_route(row, payload["active_id"])}


def update_ai_route(conn: sqlite3.Connection, route_id: int, data: dict[str, Any] | None) -> dict[str, Any]:
    data = data if isinstance(data, dict) else {}
    _ai_routes_ready(conn)
    row = conn.execute("SELECT * FROM ai_routes WHERE id=?", (int(route_id),)).fetchone()
    if row is None:
        raise ApiError("AI 路由不存在", 404)
    existing = dict(row)
    fields = _validate_ai_route_data(data, existing)
    _check_ai_route_name(conn, fields["name"], int(route_id))
    conn.execute(
        "UPDATE ai_routes SET name=?,base_url=?,model=?,api_key=?,temperature=?,max_tokens=?,retrieval_mode=?,thinking_mode=?,updated_at=? "
        "WHERE id=?",
        (
            fields["name"], fields["base_url"], fields["model"], fields["api_key"],
            fields["temperature"], fields["max_tokens"], fields["retrieval_mode"], fields["thinking_mode"],
            now_ts(), int(route_id),
        ),
    )
    updated = conn.execute("SELECT * FROM ai_routes WHERE id=?", (int(route_id),)).fetchone()
    active = _active_ai_route_row(conn)
    if int(active["id"]) == int(route_id):
        _mirror_ai_route(conn, updated)
    conn.commit()
    payload = list_ai_routes(conn)
    return {**payload, "ok": True, "route": _public_ai_route(updated, payload["active_id"])}


def activate_ai_route(conn: sqlite3.Connection, route_id: int) -> dict[str, Any]:
    _ai_routes_ready(conn)
    row = conn.execute("SELECT * FROM ai_routes WHERE id=?", (int(route_id),)).fetchone()
    if row is None:
        raise ApiError("AI 路由不存在", 404)
    conn.execute(
        "INSERT INTO settings(key,value) VALUES('ai_active_route_id',?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (str(int(route_id)),),
    )
    _mirror_ai_route(conn, row)
    conn.commit()
    payload = list_ai_routes(conn)
    return {**payload, "ok": True}


def delete_ai_route(conn: sqlite3.Connection, route_id: int) -> dict[str, Any]:
    _ai_routes_ready(conn)
    row = conn.execute("SELECT * FROM ai_routes WHERE id=?", (int(route_id),)).fetchone()
    if row is None:
        raise ApiError("AI 路由不存在", 404)
    active = _active_ai_route_row(conn)
    if int(active["id"]) == int(route_id):
        raise ApiError("当前生效的路由不能删除，请先切换到其他路由", 400)
    conn.execute("DELETE FROM ai_routes WHERE id=?", (int(route_id),))
    conn.commit()
    payload = list_ai_routes(conn)
    return {**payload, "ok": True}


def get_settings(conn: sqlite3.Connection) -> dict[str, Any]:
    _ai_routes_ready(conn)
    result = {r["key"]: r["value"] for r in conn.execute("SELECT key,value FROM settings").fetchall()}
    result.pop("ai_api_key", None)
    route = _active_ai_route_row(conn)
    db_key = str(route["api_key"] or "").strip() if "api_key" in route.keys() else ""
    env_base = str(os.environ.get("STUDY_AI_BASE_URL", "") or "").strip()
    env_model = str(os.environ.get("STUDY_AI_MODEL", "") or "").strip()
    env_key = _ai_env_key()
    result["ai_active_route_id"] = int(route["id"])
    result["ai_active_route_name"] = route["name"]
    result["ai_routes_count"] = conn.execute("SELECT COUNT(*) c FROM ai_routes").fetchone()["c"]
    result["ai_base_url"] = str(route["base_url"] or AI_DEFAULT_BASE_URL)
    result["ai_model"] = str(route["model"] or AI_DEFAULT_MODEL)
    result["ai_temperature"] = str(route["temperature"] if route["temperature"] is not None else AI_DEFAULT_TEMPERATURE)
    result["ai_max_tokens"] = str(route["max_tokens"] if route["max_tokens"] is not None else AI_DEFAULT_MAX_TOKENS)
    result["ai_retrieval_mode"] = str(route["retrieval_mode"] or "auto")
    result["ai_thinking_mode"] = str(route["thinking_mode"] or "auto")
    env_retrieval = str(os.environ.get("STUDY_AI_RETRIEVAL_MODE", "") or "").strip()
    if env_retrieval in AI_RETRIEVAL_MODES:
        result["ai_retrieval_mode"] = env_retrieval
    env_thinking = str(os.environ.get("STUDY_AI_THINKING_MODE", "") or "").strip()
    if env_thinking in AI_THINKING_MODES:
        result["ai_thinking_mode"] = env_thinking
    if not str(result.get("ai_base_url") or "").strip():
        result["ai_base_url"] = AI_DEFAULT_BASE_URL
    if not str(result.get("ai_model") or "").strip():
        result["ai_model"] = AI_DEFAULT_MODEL
    result["ai_base_url_source"] = "env" if env_base else "db"
    if env_base:
        result["ai_base_url"] = env_base
    result["ai_model_source"] = "env" if env_model else "db"
    if env_model:
        result["ai_model"] = env_model
    result["ai_api_key_set"] = bool(env_key or db_key)
    result["ai_api_key_source"] = "env" if env_key else ("db" if db_key else "")
    ai_base = str(result.get("ai_base_url") or "").strip()
    ai_model = str(result.get("ai_model") or "").strip()
    result["ai_configured"] = bool(ai_base and ai_model and (env_key or db_key or _ai_host_is_local(ai_base)))
    result["today"] = _today()
    result["server_time"] = now_ts()
    result["app_name"] = APP_NAME
    result["app_version"] = APP_VERSION
    result["db_path"] = str(DB_PATH)
    return result


def update_settings(conn: sqlite3.Connection, data: dict[str, Any]) -> dict[str, Any]:
    data = data if isinstance(data, dict) else {}
    non_ai_allowed = {
        "exam_name", "exam_date", "exam_date_note", "weekday_minutes", "weekend_minutes", "daily_question_goal",
    }
    ai_map = {
        "ai_base_url": "base_url",
        "ai_model": "model",
        "ai_api_key": "api_key",
        "ai_temperature": "temperature",
        "ai_max_tokens": "max_tokens",
        "ai_retrieval_mode": "retrieval_mode",
        "ai_thinking_mode": "thinking_mode",
    }
    for key in non_ai_allowed:
        if key not in data:
            continue
        value = str(data[key] if data[key] is not None else "").strip()
        if key == "exam_date" and not _parse_date(value):
            raise ApiError("考试日期格式应为 YYYY-MM-DD")
        if key in {"weekday_minutes", "weekend_minutes", "daily_question_goal"}:
            if not value.isdigit() or int(value) < 0:
                raise ApiError("时间目标应为非负整数")
        conn.execute(
            "INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value)
        )
    has_ai = any(key in data for key in ai_map) or bool(data.get("ai_api_key_clear"))
    if has_ai:
        existing = get_ai_route_config(conn)
        route_data: dict[str, Any] = {}
        old_auto_name = _derive_ai_route_name(str(existing.get("base_url") or ""), str(existing.get("model") or ""))
        for old_key, new_key in ai_map.items():
            if old_key not in data:
                continue
            value = data[old_key]
            if old_key == "ai_base_url" and not str(value or "").strip():
                value = AI_DEFAULT_BASE_URL
            route_data[new_key] = value
        if data.get("ai_api_key_clear"):
            route_data["clear_api_key"] = True
        fields = _validate_ai_route_data(route_data, existing)
        if str(existing.get("name") or "").strip() == old_auto_name and not route_data.get("name"):
            fields["name"] = _derive_ai_route_name(fields["base_url"], fields["model"])
        conn.execute(
            "UPDATE ai_routes SET name=?,base_url=?,model=?,api_key=?,temperature=?,max_tokens=?,retrieval_mode=?,thinking_mode=?,updated_at=? "
            "WHERE id=?",
            (
                fields["name"], fields["base_url"], fields["model"], fields["api_key"],
                fields["temperature"], fields["max_tokens"], fields["retrieval_mode"], fields["thinking_mode"],
                now_ts(), int(existing["id"]),
            ),
        )
        row = conn.execute("SELECT * FROM ai_routes WHERE id=?", (int(existing["id"]),)).fetchone()
        _mirror_ai_route(conn, row)
    conn.commit()
    return get_settings(conn)


def _exam_countdown(conn: sqlite3.Connection) -> dict[str, Any]:
    exam_date = get_settings(conn).get("exam_date", "")
    d = _parse_date(exam_date)
    if not d:
        return {"exam_date": exam_date, "days_left": None}
    days = (d - date.today()).days
    return {"exam_date": exam_date, "days_left": days, "days_text": f"还有 {days} 天" if days >= 0 else f"已过 {abs(days)} 天"}


def _streak(conn: sqlite3.Connection) -> int:
    rows = conn.execute("SELECT DISTINCT substr(answered_at,1,10) d FROM attempts ORDER BY d DESC").fetchall()
    dates = {_parse_date(r["d"]) for r in rows if _parse_date(r["d"])}
    if not dates:
        return 0
    today = date.today()
    if today not in dates and (today - timedelta(days=1)) not in dates:
        return 0
    cur = today if today in dates else today - timedelta(days=1)
    n = 0
    while cur in dates:
        n += 1
        cur -= timedelta(days=1)
    return n


def _activity(conn: sqlite3.Connection, days: int = 14) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT substr(answered_at,1,10) d, COUNT(*) attempts, "
        "COALESCE(SUM(CASE WHEN is_correct=1 THEN 1 ELSE 0 END),0) correct FROM attempts GROUP BY d"
    ).fetchall()
    by_day = {r["d"]: {"attempts": r["attempts"], "correct": r["correct"]} for r in rows}
    out = []
    for i in range(days - 1, -1, -1):
        day = (date.today() - timedelta(days=i)).isoformat()
        v = by_day.get(day, {"attempts": 0, "correct": 0})
        out.append({"date": day, "attempts": v["attempts"], "correct": v["correct"]})
    return out


def get_stats(conn: sqlite3.Connection) -> dict[str, Any]:
    sync_plan_progress(conn)
    chapters = list_chapters(conn)
    totals = conn.execute(
        "SELECT COUNT(*) attempts, COALESCE(SUM(CASE WHEN is_correct=1 THEN 1 ELSE 0 END),0) correct, "
        "COUNT(DISTINCT question_id) covered FROM attempts"
    ).fetchone()
    question_total = conn.execute("SELECT COUNT(*) c FROM questions WHERE active=1").fetchone()["c"]
    kp = conn.execute(
        "SELECT COUNT(*) total, SUM(CASE WHEN mastery_status='mastered' THEN 1 ELSE 0 END) mastered, "
        "SUM(CASE WHEN mastery_status='learning' THEN 1 ELSE 0 END) learning FROM knowledge_points WHERE archived=0"
    ).fetchone()
    wrong = get_wrong_book_stats(conn)
    plans = conn.execute("SELECT COUNT(*) c FROM study_plans WHERE status='active'").fetchone()["c"]
    active_tasks = conn.execute(
        "SELECT COUNT(*) total, COALESCE(SUM(CASE WHEN t.status='completed' THEN 1 ELSE 0 END),0) done FROM plan_tasks t "
        "JOIN study_plans p ON p.id=t.plan_id WHERE p.status='active'"
    ).fetchone()
    return {
        "questions_total": question_total,
        "attempts_total": totals["attempts"],
        "correct_total": totals["correct"],
        "questions_covered": totals["covered"],
        "overall_accuracy": round(totals["correct"] * 100 / totals["attempts"], 1) if totals["attempts"] else None,
        "knowledge_total": kp["total"] or 0,
        "knowledge_mastered": kp["mastered"] or 0,
        "knowledge_learning": kp["learning"] or 0,
        "wrong": wrong,
        "plans_active": plans,
        "active_plan_tasks_total": active_tasks["total"],
        "active_plan_tasks_done": active_tasks["done"],
        "chapters": chapters,
        "streak_days": _streak(conn),
        "activity": _activity(conn, 14),
    }


def get_dashboard(conn: sqlite3.Connection) -> dict[str, Any]:
    settings = get_settings(conn)
    today = _today()
    sync_plan_progress(conn)
    stats = get_stats(conn)
    today_tasks = [
        _task_dict(conn, r) for r in conn.execute(
            "SELECT t.*, c.name AS chapter_name FROM plan_tasks t LEFT JOIN chapters c ON c.id=t.chapter_id JOIN study_plans p ON p.id=t.plan_id "
            "WHERE t.task_date=? AND p.status='active' ORDER BY t.status='completed', t.priority, t.sort_order", (today,)
        ).fetchall()
    ]
    overdue_tasks = [
        _task_dict(conn, r) for r in conn.execute(
            "SELECT t.*, c.name AS chapter_name FROM plan_tasks t LEFT JOIN chapters c ON c.id=t.chapter_id JOIN study_plans p ON p.id=t.plan_id "
            "WHERE t.task_date<? AND t.status='pending' AND p.status='active' ORDER BY t.task_date DESC LIMIT 8", (today,)
        ).fetchall()
    ]
    upcoming = [
        _task_dict(conn, r) for r in conn.execute(
            "SELECT t.*, c.name AS chapter_name FROM plan_tasks t LEFT JOIN chapters c ON c.id=t.chapter_id JOIN study_plans p ON p.id=t.plan_id "
            "WHERE t.task_date>? AND t.status='pending' AND p.status='active' ORDER BY t.task_date, t.sort_order LIMIT 8", (today,)
        ).fetchall()
    ]
    recent_attempts = []
    for r in conn.execute(
        "SELECT a.id,a.question_id,a.is_correct,a.score,a.answered_at,q.stem,c.name AS chapter_name FROM attempts a "
        "JOIN questions q ON q.id=a.question_id LEFT JOIN chapters c ON c.id=q.chapter_id ORDER BY a.answered_at DESC, a.id DESC LIMIT 8"
    ).fetchall():
        d = dict(r)
        d["is_correct"] = None if d["is_correct"] is None else bool(d["is_correct"])
        recent_attempts.append(d)
    due_wrong = _due_wrong_count(conn, today)
    return {
        "today": today,
        "settings": settings,
        "countdown": _exam_countdown(conn),
        "stats": stats,
        "today_tasks": today_tasks,
        "overdue_tasks": overdue_tasks,
        "upcoming_tasks": upcoming,
        "recent_attempts": recent_attempts,
        "due_wrong_count": due_wrong,
    }


def sync_import(conn: sqlite3.Connection) -> dict[str, Any]:
    from .importer import import_all
    stats = import_all(conn)
    return stats


def ingest(conn: sqlite3.Connection, bundle: dict[str, Any], label: str = "api-bundle") -> dict[str, Any]:
    from .importer import ingest_bundle
    return ingest_bundle(bundle, conn, label)


# ---------- 导出 / 备份 ----------

def export_json(conn: sqlite3.Connection) -> dict[str, Any]:
    tables = [
        "settings", "chapters", "documents", "knowledge_points", "questions", "papers", "paper_questions",
        "study_plans", "study_phases", "plan_tasks", "quiz_sessions", "session_questions", "attempts", "wrong_book",
        "task_deliverables",
    ]
    out: dict[str, Any] = {"app": APP_NAME, "version": APP_VERSION, "exported_at": now_ts(), "tables": {}}
    for t in tables:
        rows = [dict(r) for r in conn.execute(f"SELECT * FROM {t}").fetchall()]
        out["tables"][t] = rows
    return out


def backup_database(conn: sqlite3.Connection) -> Path:
    backup_dir = DB_PATH.parent / "backups"
    backup_dir.mkdir(parents=True, exist_ok=True)
    target = backup_dir / f"study_backup_{datetime.now().strftime('%Y%m%d_%H%M%S')}.db"
    dest = sqlite3.connect(str(target))
    try:
        conn.backup(dest)
    finally:
        dest.close()
    return target
