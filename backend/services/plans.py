"""任务规则、学习计划、阶段、任务与交付物（plans / phases / tasks）。"""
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
from ..db import connect, get_setting, json_dumps, json_loads, now_ts, set_setting, today_str

from .core import ApiError, PHASE_STATUS_LABELS, PLAN_STATUSES, TASK_AUTO_KINDS, TASK_RULE_KINDS, TASK_STATUSES, TASK_TYPE_LABELS, _clamp_float, _parse_date, _safe_int, _today, transaction


PLAN_DIRTY_KEY = "plan_dirty"
PLAN_SYNCED_AT_KEY = "plan_synced_at"
PLAN_SYNCED_DAY_KEY = "plan_synced_day"
PLAN_INTERNAL_SETTING_KEYS = frozenset({PLAN_DIRTY_KEY, PLAN_SYNCED_AT_KEY, PLAN_SYNCED_DAY_KEY})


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
    raw_pid = raw.get("paper_id")
    pid = _safe_int(raw_pid) or None
    if raw_pid is None:
        raw_pid_provided = False
    elif isinstance(raw_pid, bool):
        raw_pid_provided = raw_pid
    elif isinstance(raw_pid, (int, float)):
        raw_pid_provided = raw_pid != 0
    elif isinstance(raw_pid, str):
        raw_pid_provided = raw_pid.strip() not in ("", "0")
    else:
        raw_pid_provided = True  # list/dict 等非法类型

    # 套卷缺失/非法时优雅降级为“无套卷复习”（paper_fallback="no_review"），不再抛 404。
    # 显式 chapter_ids 优先；其次用任务行 chapter_id、标题/描述中的章节提示推断。
    paper_fallback = ""
    fallback_reason = ""
    if pid and not conn.execute("SELECT 1 FROM papers WHERE id=?", (pid,)).fetchone():
        paper_fallback = "no_review"
        fallback_reason = "原套卷不可用（关联套卷不存在），已降级为无套卷复习，请关联章节或重新选择套卷"
        pid = None
    elif raw_pid is not None and pid is None and raw_pid_provided:
        paper_fallback = "no_review"
        fallback_reason = "原套卷不可用（关联套卷编号无效），已降级为无套卷复习，请关联章节或重新选择套卷"
    elif not pid and raw.get("paper_fallback"):
        # 已是降级规则：再次规范化时保留降级标记与原因，直到重新选择了有效套卷。
        paper_fallback = str(raw.get("paper_fallback") or "")
        fallback_reason = str(raw.get("fallback_reason") or "")
    fallback_active = bool(paper_fallback)

    cids = _rule_chapters(raw)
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
    if fallback_active:
        # 降级后不再强制/自动选套卷；无章节时保持空 chapter_ids，由 _test_requirement 给出可解释的 blocked。
        require_paper = False
    else:
        require_paper = bool(raw.get("require_paper")) and not pid
    if not cids and kind in ("test", "combo") and not require_paper and not fallback_active:
        cids = all_ids.copy()
    rule = {
        "kind": kind, "paper_id": pid, "require_paper": require_paper,
        "chapter_ids": cids,
        "min_questions": int(_clamp_float(raw.get("min_questions", 10), 1, 200, 10)),
        "min_score_pct": round(_clamp_float(raw.get("min_score_pct", 60), 0, 100, 60), 1),
        "session_mode": mode,
    }
    if kind in ("test", "combo"):
        # 默认严格模式：题库不足时阻塞并解释；仅接受自动适配的旧基线任务/手动勾选任务为 True。
        rule["allow_auto_adapt"] = bool(raw.get("allow_auto_adapt", False))
    if fallback_active:
        rule["paper_fallback"] = paper_fallback
        rule["fallback_reason"] = fallback_reason
    return rule


def _task_rule(conn: sqlite3.Connection, row: sqlite3.Row) -> dict[str, Any]:
    raw = json_loads(row["rule_json"], {}) if row["rule_json"] else {}
    if isinstance(raw, dict) and raw.get("kind") in TASK_RULE_KINDS and "deliverable_required" not in raw:
        raw_for_norm = raw
        if (str(row["source"] or "") == "baseline" and raw.get("kind") in ("test", "combo")
                and "allow_auto_adapt" not in raw):
            # 兼容旧基线：历史上“按可用题量适配”的任务显式视为已接受适配，由 _backfill_plan_rules 写回。
            raw_for_norm = {**raw, "allow_auto_adapt": True}
        return _normalize_task_rule(conn, raw_for_norm, row["task_type"], row["chapter_id"], row["title"],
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
    allow_auto_adapt = bool(rule.get("allow_auto_adapt", False))
    mode = str(rule.get("session_mode") or "practice")
    pid = _safe_int(rule.get("paper_id")) or None
    paper_fallback = str(rule.get("paper_fallback") or "")
    fallback_reason = str(rule.get("fallback_reason") or "")
    if pid:
        if conn.execute("SELECT 1 FROM papers WHERE id=?", (pid,)).fetchone():
            paper_fallback = ""
            fallback_reason = ""
        else:
            # 兼容旧数据/直接调用：关联套卷已不存在时不再报错或阻塞，降级为按章节/无套卷复习。
            pid = None
            if not paper_fallback:
                paper_fallback = "no_review"
            if not fallback_reason:
                fallback_reason = "原套卷不可用（关联套卷不存在），已降级为无套卷复习，请关联章节或重新选择套卷"
    cids = _rule_chapters(rule)
    if not cids and row["chapter_id"] and not rule.get("require_paper"):
        cids = [int(row["chapter_id"])]
    require_paper = bool(rule.get("require_paper")) and not pid and not paper_fallback
    available = 0
    blocked = False
    reason = ""
    blocked_code = ""
    shortage: dict[str, int] | None = None
    auto_paper_id = pid
    best: dict[str, Any] | None = None
    rows: list[sqlite3.Row] = []
    try:
        min_date = str(row["task_date"] or "")
    except (KeyError, IndexError):
        min_date = ""

    def pct_of(s: sqlite3.Row) -> float:
        max_score = float(s["max_score"] or 0)
        return round(float(s["earned"] or 0) * 100 / max_score, 1) if max_score > 0 else 0.0

    def mark_shortage() -> None:
        nonlocal blocked, reason, blocked_code, shortage
        blocked = True
        shortage = {"available": int(available), "required": int(planned_minq)}
        blocked_code = "question_bank_insufficient"
        reason = f"题库不足，待导入：当前 {available} 题 / 需要 {planned_minq} 题"

    def adapt_or_block() -> None:
        """题量不足时：仅显式接受适配的规则按可用题量调整，否则阻塞并标记题库不足。"""
        nonlocal minq, adjusted
        if minq <= available:
            return
        if allow_auto_adapt and available > 0:
            minq, adjusted = available, True
        else:
            mark_shortage()

    if pid:
        paper = conn.execute("SELECT id FROM papers WHERE id=?", (pid,)).fetchone()
        if not paper:
            blocked, reason = True, "关联的套卷不存在"
            blocked_code = "missing_paper"
        else:
            available = int(conn.execute(
                "SELECT COUNT(*) c FROM paper_questions pq JOIN questions q ON q.id=pq.question_id "
                "WHERE pq.paper_id=? AND q.active=1", (pid,)
            ).fetchone()["c"] or 0)
            adapt_or_block()
            if not blocked:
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
        adapt_or_block()
        if not blocked:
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
    else:
        if not cids:
            if paper_fallback:
                blocked, reason = True, fallback_reason or "原套卷不可用，已降级为无套卷复习，请关联章节或重新选择套卷"
                blocked_code = "paper_fallback"
            else:
                blocked, reason = True, "尚未关联套卷或章节"
                blocked_code = "missing_scope"
        else:
            marks = ",".join("?" for _ in cids)
            available = int(conn.execute(
                f"SELECT COUNT(*) c FROM questions WHERE active=1 AND chapter_id IN ({marks})", cids
            ).fetchone()["c"] or 0)
            if available <= 0:
                mark_shortage()
            else:
                adapt_or_block()
            if not blocked:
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
    if paper_fallback and fallback_reason and fallback_reason not in detail:
        detail = f"{detail}；{fallback_reason}" if detail else fallback_reason
    text = f"完成 ≥{minq} 题且得分率 ≥{target}%"
    if adjusted:
        text += f"（已按可用题量调整：当前题库可用 {minq} 题，原计划 ≥{planned_minq} 题）"
    req = {
        "code": "test", "label": "日常测试", "text": text,
        "met": met, "blocked": blocked, "ratio": ratio, "best": best,
        "detail": detail,
    }
    if blocked:
        req["blocked_reason"] = reason
        if shortage:
            req["shortage"] = shortage
    if paper_fallback:
        req["paper_fallback"] = paper_fallback
        req["fallback_reason"] = fallback_reason
    info = {
        "paper_id": auto_paper_id or None, "chapter_ids": cids, "min_questions": minq,
        "planned_min_questions": planned_minq, "adjusted_questions": adjusted,
        "allow_auto_adapt": allow_auto_adapt,
        "min_score_pct": target, "session_mode": mode, "require_paper": require_paper,
        "available": available, "blocked": blocked, "reason": reason,
        "blocked_code": blocked_code, "shortage": shortage,
        "can_start": not blocked, "best": best,
        "paper_fallback": paper_fallback or None, "fallback_reason": fallback_reason,
    }
    return req, info


def _wrong_requirement(conn: sqlite3.Connection, row: sqlite3.Row) -> dict[str, Any]:
    """错题回炉：任务日当天及之前到期的待复习错题清空后自动达标。"""
    from .wrongbook import _due_wrong_count  # lazy import: 避免跨域循环导入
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
    blocked_reason = ""
    blocked_label = ""
    blocked_code = ""
    shortage: dict[str, int] | None = None
    if status == "blocked":
        parts: list[str] = []
        for r in reqs:
            if not r.get("blocked"):
                continue
            msg = str(r.get("blocked_reason") or r.get("detail") or "").strip()
            if msg and msg not in parts:
                parts.append(msg)
        blocked_reason = "；".join(parts)
        if test_info and test_info.get("blocked"):
            blocked_code = str(test_info.get("blocked_code") or "")
            raw_shortage = test_info.get("shortage")
            if blocked_code == "question_bank_insufficient" and isinstance(raw_shortage, dict):
                shortage = {
                    "available": int(raw_shortage.get("available") or 0),
                    "required": int(raw_shortage.get("required") or 0),
                }
                blocked_label = f"题库不足，待导入 {shortage['available']}/{shortage['required']}"
        if not blocked_label:
            blocked_label = "待补充条件"
    return {
        "rule": rule, "requirements": reqs, "met": all_met, "status": status, "label": label,
        "percent": percent, "met_count": met_count, "requirement_count": len(reqs),
        "test": test_info, "blocked_reason": blocked_reason, "blocked_label": blocked_label,
        "blocked_code": blocked_code, "shortage": shortage,
    }


def _task_links(conn: sqlite3.Connection, row: sqlite3.Row, rule: dict[str, Any], ev: dict[str, Any]) -> list[dict[str, Any]]:
    from .wrongbook import _due_wrong_count  # lazy import: 避免跨域循环导入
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
               ev: dict[str, Any] | None = None, cache: dict[str, Any] | None = None,
               light: bool = False) -> dict[str, Any]:
    d = dict(row)
    if "chapter_name" not in d:
        ch = conn.execute("SELECT name FROM chapters WHERE id=?", (d.get("chapter_id"),)).fetchone()
        d["chapter_name"] = ch["name"] if ch else ""
    cache_key = ("task", d["id"]) if cache is not None else None
    cached = cache.get(cache_key) if cache_key is not None else None
    if cached is not None:
        rule, ev = cached
    else:
        rule = rule if rule is not None else _task_rule(conn, row)
        if ev is None:
            ev = _evaluate_task_rule(conn, row, rule)
        if cache_key is not None:
            cache[cache_key] = (rule, ev)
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
    d["blocked_reason"] = ev.get("blocked_reason", "")
    d["blocked_label"] = ev.get("blocked_label", "")
    d["blocked_code"] = ev.get("blocked_code", "")
    d["shortage"] = ev.get("shortage")
    if light:
        d["links"] = []
        d["deliverable"] = None
        d["note"] = ""
        d["note_link"] = ""
    else:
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
    with transaction(conn):
        changed = False
        for row in conn.execute("SELECT * FROM plan_tasks").fetchall():
            raw = json_loads(row["rule_json"], {}) if row["rule_json"] else {}
            raw_for_norm = raw
            if (isinstance(raw, dict) and str(row["source"] or "") == "baseline"
                    and raw.get("kind") in ("test", "combo") and "allow_auto_adapt" not in raw):
                # 旧基线任务显式迁移为允许适配，不重置任何完成状态。
                raw_for_norm = {**raw, "allow_auto_adapt": True}
            rule = _normalize_task_rule(conn, raw_for_norm, row["task_type"], row["chapter_id"], row["title"],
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


def mark_plan_dirty(conn: sqlite3.Connection) -> None:
    """标记计划自动判定需要重新同步（写入调用方事务内，随业务写入一起提交）。"""
    with transaction(conn):
        set_setting(conn, PLAN_DIRTY_KEY, "1")


def _max_plan_source_ts(conn: sqlite3.Connection) -> str:
    row = conn.execute(
        "SELECT MAX(v) AS max_ts FROM ("
        "SELECT MAX(answered_at) AS v FROM attempts "
        "UNION ALL SELECT MAX(graded_at) FROM attempts "
        "UNION ALL SELECT MAX(updated_at) FROM wrong_book "
        "UNION ALL SELECT MAX(notes_completed_at) FROM chapters "
        "UNION ALL SELECT MAX(created_at) FROM questions "
        "UNION ALL SELECT MAX(updated_at) FROM questions "
        "UNION ALL SELECT MAX(created_at) FROM papers "
        "UNION ALL SELECT MAX(updated_at) FROM papers"
        ")"
    ).fetchone()
    return str(row["max_ts"] or "")


def _plan_sync_needed(conn: sqlite3.Connection) -> bool:
    dirty = str(get_setting(conn, PLAN_DIRTY_KEY, "") or "").strip()
    if dirty not in ("", "0"):
        return True
    synced_at = str(get_setting(conn, PLAN_SYNCED_AT_KEY, "") or "").strip()
    synced_day = str(get_setting(conn, PLAN_SYNCED_DAY_KEY, "") or "").strip()
    if not synced_at or synced_day != _today():
        return True
    max_ts = _max_plan_source_ts(conn)
    if not max_ts:
        return False
    try:
        return datetime.fromisoformat(max_ts) > datetime.fromisoformat(synced_at)
    except (TypeError, ValueError):
        return True


def _mark_plan_synced(conn: sqlite3.Connection) -> None:
    set_setting(conn, PLAN_SYNCED_AT_KEY, now_ts())
    set_setting(conn, PLAN_SYNCED_DAY_KEY, _today())
    set_setting(conn, PLAN_DIRTY_KEY, "0")


def sync_plan_progress(conn: sqlite3.Connection, plan_id: int | None = None) -> int:
    """按任务规则自动勾选任务，并刷新阶段状态。无需用户手动维护，可幂等重复调用。"""
    with transaction(conn, immediate=True):
        return _sync_plan_progress_body(conn, plan_id)


def sync_plan_progress_if_needed(conn: sqlite3.Connection) -> int:
    """读路径使用的计划同步守卫：仅在数据源更新或脏标记存在时获取写锁并同步。"""
    if not _plan_sync_needed(conn):
        return 0
    with transaction(conn, immediate=True):
        # 并发读请求可能都在锁外看到旧标记；进入写事务后重新检查，后到者只读返回。
        if not _plan_sync_needed(conn):
            return 0
        return _sync_plan_progress_body(conn, None)


def _sync_plan_progress_body(conn: sqlite3.Connection, plan_id: int | None = None) -> int:
    _backfill_plan_rules(conn)
    where = "WHERE plan_id=?" if plan_id is not None else ""
    params: list[Any] = [plan_id] if plan_id is not None else []
    changed = 0
    cache: dict[str, Any] = {}
    for t in conn.execute(f"SELECT * FROM plan_tasks {where}", params).fetchall():
        rule = _task_rule(conn, t)
        if rule.get("kind") == "manual":
            continue
        ev = _evaluate_task_rule(conn, t, rule)
        cache[("task", t["id"])] = (rule, ev)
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
            tdicts = [_task_dict(conn, tr, cache=cache, light=True) for tr in trows]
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
    if plan_id is None:
        _mark_plan_synced(conn)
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
    sync_plan_progress_if_needed(conn)
    where = ["1=1"]
    args: list[Any] = []
    if params.get("status"):
        where.append("status=?")
        args.append(params["status"])
    rows = conn.execute(f"SELECT * FROM study_plans WHERE {' AND '.join(where)} ORDER BY start_date DESC, id DESC", args).fetchall()
    plans = [_plan_dict(conn, r) for r in rows]
    return {"items": plans, "total": len(plans)}


def get_plan(conn: sqlite3.Connection, plan_id: int) -> dict[str, Any]:
    sync_plan_progress_if_needed(conn)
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
    with transaction(conn):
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
        mark_plan_dirty(conn)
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
        with transaction(conn):
            conn.execute(f"UPDATE study_plans SET {sets} WHERE id=?", list(fields.values()) + [plan_id])
            mark_plan_dirty(conn)
    return get_plan(conn, plan_id)


def delete_plan(conn: sqlite3.Connection, plan_id: int) -> dict[str, Any]:
    get_plan(conn, plan_id)
    with transaction(conn):
        conn.execute("DELETE FROM study_plans WHERE id=?", (plan_id,))
        mark_plan_dirty(conn)
    return {"ok": True}


def add_task(conn: sqlite3.Connection, plan_id: int, data: dict[str, Any]) -> dict[str, Any]:
    get_plan(conn, plan_id)
    phase_id = _safe_int(data.get("phase_id")) or None
    if phase_id and not conn.execute("SELECT 1 FROM study_phases WHERE id=? AND plan_id=?", (phase_id, plan_id)).fetchone():
        raise ApiError("阶段不属于该计划")
    max_order = conn.execute("SELECT COALESCE(MAX(sort_order),0) m FROM plan_tasks WHERE plan_id=?", (plan_id,)).fetchone()["m"]
    with transaction(conn):
        _insert_task(conn, plan_id, phase_id, data, max_order + 1)
        mark_plan_dirty(conn)
    return get_plan(conn, plan_id)


def update_task(conn: sqlite3.Connection, task_id: int, data: dict[str, Any]) -> dict[str, Any]:
    row = conn.execute("SELECT * FROM plan_tasks WHERE id=?", (task_id,)).fetchone()
    if not row:
        raise ApiError("任务不存在", 404)
    sync_plan_progress_if_needed(conn)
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
        with transaction(conn):
            conn.execute(f"UPDATE plan_tasks SET {sets} WHERE id=?", list(fields.values()) + [task_id])
            mark_plan_dirty(conn)
    sync_plan_progress(conn)
    return get_task(conn, task_id)


def get_task(conn: sqlite3.Connection, task_id: int) -> dict[str, Any]:
    row = conn.execute(
        "SELECT t.*, c.name AS chapter_name FROM plan_tasks t LEFT JOIN chapters c ON c.id=t.chapter_id WHERE t.id=?", (task_id,)
    ).fetchone()
    if not row:
        raise ApiError("任务不存在", 404)
    sync_plan_progress_if_needed(conn)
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
    with transaction(conn):
        conn.execute("DELETE FROM plan_tasks WHERE id=?", (task_id,))
        mark_plan_dirty(conn)
    sync_plan_progress(conn)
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
    with transaction(conn):
        conn.execute(
            "INSERT INTO study_phases(plan_id,uid,name,start_date,end_date,goal,sort_order,status,criteria_json) VALUES(?,?,?,?,?,?,?,?,?)",
            (plan_id, f"phase-user:{uuid.uuid4().hex[:12]}", name, start_date, end_date, str(data.get("goal") or ""), max_order + 1, "pending", criteria),
        )
        mark_plan_dirty(conn)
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
        with transaction(conn):
            conn.execute(f"UPDATE study_phases SET {sets} WHERE id=?", list(fields.values()) + [phase_id])
            mark_plan_dirty(conn)
        sync_plan_progress(conn)
    return get_plan(conn, row["plan_id"])


def delete_phase(conn: sqlite3.Connection, phase_id: int) -> dict[str, Any]:
    row = conn.execute("SELECT plan_id FROM study_phases WHERE id=?", (phase_id,)).fetchone()
    if not row:
        raise ApiError("阶段不存在", 404)
    with transaction(conn):
        conn.execute("DELETE FROM study_phases WHERE id=?", (phase_id,))
        mark_plan_dirty(conn)
    sync_plan_progress(conn)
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
    with transaction(conn):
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
        mark_plan_dirty(conn)
    sync_plan_progress(conn)
    return get_task(conn, task_id)


def start_task_test(conn: sqlite3.Connection, task_id: int, data: dict[str, Any] | None = None) -> dict[str, Any]:
    from .sessions import create_session  # lazy import: 避免跨域循环导入
    row = conn.execute("SELECT * FROM plan_tasks WHERE id=?", (task_id,)).fetchone()
    if not row:
        raise ApiError("任务不存在", 404)
    data = data if isinstance(data, dict) else {}
    sync_plan_progress_if_needed(conn)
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


__all__ = [
    '_chapter_hints',
    '_chapter_has_kp',
    '_all_chapter_ids',
    '_extract_question_target',
    '_rule_chapters',
    '_infer_task_rule',
    '_default_session_mode',
    '_normalize_phase_criteria',
    '_normalize_task_rule',
    '_task_rule',
    '_deliverable_for_task',
    '_mode_filter',
    '_notes_requirement',
    '_test_requirement',
    '_wrong_requirement',
    '_evaluate_task_rule',
    '_task_links',
    '_task_dict',
    '_summarize_phase',
    '_backfill_plan_rules',
    'PLAN_DIRTY_KEY',
    'PLAN_SYNCED_AT_KEY',
    'PLAN_SYNCED_DAY_KEY',
    'PLAN_INTERNAL_SETTING_KEYS',
    'mark_plan_dirty',
    '_max_plan_source_ts',
    '_plan_sync_needed',
    '_mark_plan_synced',
    'sync_plan_progress',
    'sync_plan_progress_if_needed',
    '_plan_dict',
    'list_plans',
    'get_plan',
    'create_plan',
    '_insert_task',
    'update_plan',
    'delete_plan',
    'add_task',
    'update_task',
    'get_task',
    'delete_task',
    'add_phase',
    'update_phase',
    'delete_phase',
    'save_task_deliverable',
    'start_task_test',
]
