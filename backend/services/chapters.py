"""章节、知识点与文档（chapters / knowledge / documents）。"""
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

from .core import ApiError, MASTERY_STATUSES, _safe_int, transaction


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
    from .plans import mark_plan_dirty, sync_plan_progress  # lazy import: 避免跨域循环导入
    row = conn.execute("SELECT id FROM chapters WHERE id=?", (chapter_id,)).fetchone()
    if not row:
        raise ApiError("章节不存在", 404)
    raw = data.get("completed", data.get("notes_completed"))
    if raw is None:
        raise ApiError("缺少 completed")
    completed = bool(raw)
    with transaction(conn):
        conn.execute(
            "UPDATE chapters SET notes_completed=?, notes_completed_at=? WHERE id=?",
            (1 if completed else 0, now_ts() if completed else None, chapter_id),
        )
        mark_plan_dirty(conn)
    sync_plan_progress(conn)
    for ch in list_chapters(conn):
        if int(ch["id"]) == int(chapter_id):
            return ch
    raise ApiError("章节不存在", 404)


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
    from .plans import mark_plan_dirty, sync_plan_progress  # lazy import: 避免跨域循环导入
    title = str(data.get("title") or "").strip()
    if not title:
        raise ApiError("知识点标题不能为空")
    ts = now_ts()
    uid = f"kp-user:{uuid.uuid4().hex[:12]}"
    content = str(data.get("content") or "")
    with transaction(conn):
        cur = conn.execute(
            "INSERT INTO knowledge_points(uid,chapter_id,document_id,title,content,summary,tags_json,importance,"
            "mastery_status,created_at,updated_at,user_modified) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (uid, _safe_int(data.get("chapter_id")) or None, _safe_int(data.get("document_id")) or None, title, content,
             str(data.get("summary") or content[:160]), json_dumps(data.get("tags") or ["自建"]),
             str(data.get("importance") or "normal"), "not_started", ts, ts, 1),
        )
        mark_plan_dirty(conn)
    sync_plan_progress(conn)
    return get_knowledge(conn, cur.lastrowid)


def update_knowledge(conn: sqlite3.Connection, kp_id: int, data: dict[str, Any]) -> dict[str, Any]:
    from .plans import mark_plan_dirty, sync_plan_progress  # lazy import: 避免跨域循环导入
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
        with transaction(conn):
            conn.execute(f"UPDATE knowledge_points SET {sets} WHERE id=?", list(fields.values()) + [kp_id])
            mark_plan_dirty(conn)
    sync_plan_progress(conn)
    return get_knowledge(conn, kp_id)


def delete_knowledge(conn: sqlite3.Connection, kp_id: int) -> dict[str, Any]:
    from .plans import mark_plan_dirty, sync_plan_progress  # lazy import: 避免跨域循环导入
    get_knowledge(conn, kp_id)
    with transaction(conn):
        conn.execute("UPDATE knowledge_points SET archived=1,user_modified=1,updated_at=? WHERE id=?", (now_ts(), kp_id))
        mark_plan_dirty(conn)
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
    with transaction(conn):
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
        with transaction(conn):
            conn.execute(f"UPDATE documents SET {sets} WHERE id=?", list(fields.values()) + [doc_id])
    return get_document(conn, doc_id)


__all__ = [
    'list_chapters',
    'set_chapter_notes',
    'list_knowledge',
    'get_knowledge',
    'create_knowledge',
    'update_knowledge',
    'delete_knowledge',
    'list_documents',
    'get_document',
    'create_document',
    'update_document',
]
