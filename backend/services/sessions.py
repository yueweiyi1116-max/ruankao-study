"""答题会话、作答记录、归档与评估快照（sessions / attempts / archives）。"""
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

from .core import ApiError, MODE_LABELS, OBJECTIVE_TYPES, REVIEW_INTERVALS, _ans_list, _norm_judge, _norm_text, _now_dt, _safe_int, transaction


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
    from .questions import _question_dict  # lazy import: 避免跨域循环导入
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
    from .plans import mark_plan_dirty  # lazy import: 避免跨域循环导入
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
        mark_plan_dirty(conn)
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
        mark_plan_dirty(conn)
    else:
        interval_days = REVIEW_INTERVALS[new_stage - 1]
        next_at = (_now_dt() + timedelta(days=interval_days)).isoformat(timespec="seconds")
        conn.execute(
            "UPDATE wrong_book SET status='pending',stage=?,correct_streak=?,review_count=COALESCE(review_count,0)+1,"
            "updated_at=?,last_reviewed_at=?,next_review_at=?,mastered_at=NULL,last_review_session_id=? WHERE question_id=?",
            (new_stage, streak, now, now, next_at, sid, qid),
        )
        mark_plan_dirty(conn)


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
    with transaction(conn):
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
    from .wrongbook import _wrong_due_day  # lazy import: 避免跨域循环导入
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
    with transaction(conn):
        cur = conn.execute(
            "INSERT INTO quiz_sessions(paper_id,task_id,title,mode,status,total_questions,total_score,objective_count,subjective_count,started_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?)",
            (paper_id, task_id, title, mode, "in_progress", len(qrows), total_score, objective_count, len(qrows) - objective_count, ts),
        )
        sid = cur.lastrowid
        for pos, q in enumerate(qrows, start=1):
            conn.execute("INSERT INTO session_questions(session_id,question_id,position) VALUES(?,?,?)", (sid, q["id"], pos))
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
    with transaction(conn):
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
    attempt = conn.execute("SELECT * FROM attempts WHERE id=?", (attempt_id,)).fetchone()
    result = {"attempt": _attempt_dict(attempt), "is_correct": None if is_correct is None else bool(is_correct),
              "correct_answer": json_loads(q["answer_json"], {}).get("answers", []),
              "explanation": q["explanation"], "auto_graded": bool(auto_graded)}
    return result


def grade_attempt(conn: sqlite3.Connection, sid: int, data: dict[str, Any]) -> dict[str, Any]:
    from .plans import mark_plan_dirty, sync_plan_progress  # lazy import: 避免跨域循环导入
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
    with transaction(conn):
        conn.execute(
            "UPDATE attempts SET self_score=?,self_comment=?,score=?,is_correct=?,auto_graded=0,graded_at=? WHERE id=?",
            (self_score, comment, self_score, 1 if full else 0, ts, attempt["id"]),
        )
        mark_plan_dirty(conn)
        _recalc_session(conn, sid)
        if session["status"] == "completed":
            new_attempt = _attempt_dict(conn.execute("SELECT * FROM attempts WHERE id=?", (attempt["id"],)).fetchone())
            _sync_wrongbook(conn, session, q, new_attempt)
    if session["status"] == "completed":
        archive_session(conn, sid, mark_stale=True)
        sync_plan_progress(conn)
    return {"ok": True, "session": _session_detail(conn, sid)}


def submit_session(conn: sqlite3.Connection, sid: int) -> dict[str, Any]:
    from .plans import mark_plan_dirty, sync_plan_progress  # lazy import: 避免跨域循环导入
    session = _session_row(conn, sid)
    if not session:
        raise ApiError("答题记录不存在", 404)
    if session["status"] == "completed":
        return _session_detail(conn, sid)
    qrows = _session_questions(conn, sid)
    ts = now_ts()
    with transaction(conn):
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
        mark_plan_dirty(conn)
    archive_session(conn, sid, pending=True)
    sync_plan_progress(conn)
    return _session_detail(conn, sid)


def delete_session(conn: sqlite3.Connection, sid: int) -> dict[str, Any]:
    from .plans import mark_plan_dirty, sync_plan_progress  # lazy import: 避免跨域循环导入
    if not _session_row(conn, sid):
        raise ApiError("答题记录不存在", 404)
    with transaction(conn):
        conn.execute("DELETE FROM quiz_sessions WHERE id=?", (sid,))
        mark_plan_dirty(conn)
    sync_plan_progress(conn)
    return {"ok": True}


__all__ = [
    '_session_row',
    '_attempt_dict',
    '_session_detail',
    '_correctness',
    '_review_due',
    '_session_questions',
    '_sync_wrongbook',
    '_recalc_session',
    '_archive_row',
    '_archive_dict',
    '_build_comparison',
    '_build_archive_snapshot',
    'archive_session',
    '_attach_archive',
    'create_session',
    'list_sessions',
    'list_archives',
    'get_session',
    'save_answer',
    'grade_attempt',
    'submit_session',
    'delete_session',
]
