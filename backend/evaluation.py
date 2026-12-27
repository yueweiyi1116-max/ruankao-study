"""交卷归档后的 AI 学习评价：只读取归档快照，失败不阻断交卷。"""
from __future__ import annotations

import re
import sqlite3
from typing import Any

from . import ai as ai_svc
from . import services as svc
from .db import json_dumps, now_ts

EVALUATION_SYSTEM_PROMPT = """你是“软考软件设计师”的备考教练，负责根据一次考试的答题数据，给出具体、可执行、诚实的考试评价。
必须遵守：
1. 只依据提供的成绩、章节统计、错题与对比数据，不虚构未出现的成绩或错题；知识薄弱点要落到具体章节、知识点或题目证据上。
2. 必须明确回答“较上一阶段是否有进步”：有上一阶段数据时引用得分率、客观正确率的变化数字；首次测评时明确说明“首次测评，暂无上一阶段数据”。
3. 批评要具体、对事不对人，不羞辱用户；鼓励要真诚、具体，不空泛。
4. 若存在主观题待自评，要提醒当前总分对比可能不完整。
5. 只输出最终评价正文，禁止输出思考过程、英文角色分析、字数统计、Word Count Check、自我检查、草稿、修改说明、前言或代码块围栏。
6. 用中文 Markdown 输出，第一行必须是“### 总体判断”，严格使用以下五个三级标题，顺序不变：
### 总体判断
### 知识薄弱点与加强点
### 较上一阶段的进步
### 针对性强化学习建议
### 老师评语
“老师评语”中同时包含适当的批评与鼓励。全文约 350–700 字。"""

REQUIRED_HEADINGS = ("总体判断", "知识薄弱点与加强点", "较上一阶段的进步", "针对性强化学习建议", "老师评语")


def _clean_model_text(text: str) -> str:
    value = str(text or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    value = re.sub(r"<think>.*?</think>", "", value, flags=re.IGNORECASE | re.DOTALL).strip()
    if value.startswith("```"):
        value = re.sub(r"^```[^\n]*\n?", "", value, flags=re.IGNORECASE)
        value = re.sub(r"\n?```\s*$", "", value)
        value = value.strip()
    start = re.search(r"(?m)^[ \t]*###[ \t]*总体判断[ \t]*$", value)
    if start:
        value = value[start.start():]
    meta = re.search(
        r"(?mi)^[ \t]*(?:[*_#>`\-]+[ \t]*)?"
        r"(?:Word[ \t]*Count(?:[ \t]*Check)?|字数(?:检查|统计)|自我检查|Self[-\s]?Check|"
        r"Revised[ \t]+Draft|Final[ \t]+Draft|Draft|思考过程|Thinking[ \t]+Process)\b",
        value,
    )
    if meta and meta.start() > 0:
        value = value[:meta.start()]
    return value.strip()


def _missing_headings(text: str) -> list[str]:
    positions: list[tuple[int, str]] = []
    missing: list[str] = []
    for title in REQUIRED_HEADINGS:
        match = re.search(r"(?m)^[ \t]*###[ \t]*" + re.escape(title) + r"[ \t]*$", text)
        if not match:
            missing.append(title)
        else:
            positions.append((match.start(), title))
    if missing:
        return missing
    ordered = [title for _, title in sorted(positions)]
    if ordered != list(REQUIRED_HEADINGS):
        return ["五个固定标题的顺序"]
    return []


def _short(text: Any, limit: int = 300) -> str:
    value = " ".join(str(text or "").split())
    return value if len(value) <= limit else value[:limit] + "…"


def _build_prompt(snapshot: dict[str, Any]) -> str:
    session = snapshot.get("session") or {}
    stats = snapshot.get("stats") or {}
    cmp = snapshot.get("comparison") or {}
    chapters = snapshot.get("chapters") or []
    weak_items = snapshot.get("weak_items") or []
    lines = [
        "请评价下面这次软考软件设计师考试，并给出下一步学习建议。",
        f"考试标题：{session.get('title') or '未命名'}",
        f"考试模式：{session.get('mode_label') or session.get('mode') or ''}",
        f"提交时间：{session.get('completed_at') or session.get('submitted_at') or ''}",
        f"得分：{stats.get('earned_score', 0)} / {stats.get('total_score', 0)}（得分率 {stats.get('score_pct', 0)}%）",
        f"客观题：{stats.get('objective_correct', 0)} / {stats.get('objective_count', 0)} 正确",
        f"作答情况：实际作答 {stats.get('answered_count', 0)} / {stats.get('total_questions', 0)} 题，未作答 {stats.get('unanswered_count', 0)} 题",
        f"主观题：共 {stats.get('subjective_count', 0)} 题，其中 {stats.get('subjective_pending', 0)} 题尚未自评",
        f"用时：{stats.get('time_spent_seconds', 0)} 秒",
        "",
        "章节统计（客观正确率低的章节优先列出）：",
    ]
    ordered = sorted(
        chapters,
        key=lambda c: (
            0 if c.get("weak") else 1,
            -(int(c.get("objective_wrong") or 0)),
            float(c.get("objective_accuracy") if c.get("objective_accuracy") is not None else 101),
            str(c.get("chapter_name") or ""),
        ),
    )
    for c in ordered:
        acc = c.get("objective_accuracy")
        acc_text = f"{acc}%" if acc is not None else "无客观题"
        lines.append(
            f"- {c.get('chapter_name') or '未分类'}：客观题 {c.get('objective_correct', 0)}/{c.get('objective_count', 0)}"
            f"（{acc_text}），客观错/未答 {c.get('objective_wrong', 0)}，总未作答 {c.get('unanswered', 0)}，"
            f"主观待自评 {c.get('subjective_pending', 0)}，得分 {c.get('earned_score', 0)}/{c.get('possible_score', 0)}"
        )
    lines.append("")
    lines.append("错题与薄弱条目（最多列出 40 条）：")
    if weak_items:
        status_label = {"wrong": "答错", "unanswered": "未作答", "partial": "主观题未满分"}
        for i, item in enumerate(weak_items[:40], start=1):
            ua = " / ".join(str(x) for x in item.get("user_answer") or []) or "未作答"
            ca = " / ".join(str(x) for x in item.get("correct_answer") or []) or "—"
            status = status_label.get(str(item.get("status") or ""), str(item.get("status") or ""))
            comment = f"；自评备注：{_short(item.get('self_comment'), 120)}" if item.get("self_comment") else ""
            lines.append(
                f"{i}. [{item.get('chapter_name') or '未分类'}]（{status}）{_short(item.get('stem'), 240)}\n"
                f"   你的答案：{_short(ua, 100)}；参考答案：{_short(ca, 100)}；得分 {item.get('score', 0)}/{item.get('max_score', 0)}{comment}"
            )
    else:
        lines.append("- 本次没有客观错题或未满分主观题，可在评价中肯定掌握情况并给出巩固建议。")
    lines.append("")
    lines.append("上一阶段对比：")
    if cmp.get("available"):
        prev = cmp.get("previous") or {}
        lines.append(
            f"- 上一阶段：{prev.get('title') or '未命名'}（{prev.get('completed_at') or ''}），"
            f"得分率 {prev.get('score_pct')}% → 本次 {cmp.get('current_score_pct')}%，"
            f"变化 {cmp.get('delta_score_pct')} 个百分点；"
            f"客观题正确率 {prev.get('objective_accuracy')}% → 本次 {cmp.get('current_objective_accuracy')}%，"
            f"变化 {cmp.get('delta_objective_accuracy')} 个百分点。趋势：{cmp.get('trend')}。"
        )
        lines.append(f"- 数据摘要：{cmp.get('summary')}")
    else:
        lines.append("- 首次测评，暂无上一阶段数据可供对比；请在“较上一阶段的进步”中明确说明这一点，并说明以本次成绩作为后续基线。")
    lines.append("")
    lines.append("请直接输出最终评价正文，第一行是“### 总体判断”，严格保留五个三级标题，不要输出思考过程、草稿或字数检查。")
    return "\n".join(lines)


def generate_evaluation(conn: sqlite3.Connection, sid: int) -> dict[str, Any]:
    """为已归档的考试生成 AI 评价；AI 不可用时记录失败原因并返回详情。"""
    session = svc._session_row(conn, sid)
    if not session:
        raise svc.ApiError("答题记录不存在", 404)
    if session["status"] != "completed":
        raise svc.ApiError("请先提交试卷，再生成 AI 评价", 409)
    archived = svc.archive_session(conn, sid)
    snapshot = archived.get("snapshot") or {}
    now = now_ts()
    conn.execute(
        "UPDATE exam_archives SET evaluation_status='pending', evaluation_error='', evaluation_md='', "
        "evaluation_meta_json='{}', evaluation_at=NULL, updated_at=? WHERE session_id=?",
        (now, sid),
    )
    conn.commit()
    meta: dict[str, Any] = {"comparison": snapshot.get("comparison") or {}}
    try:
        config = ai_svc._effective_config(conn)
        messages = [
            {"role": "system", "content": EVALUATION_SYSTEM_PROMPT},
            {"role": "user", "content": _build_prompt(snapshot)},
        ]
        try:
            configured_max = int(config.get("max_tokens") or 1200)
        except (TypeError, ValueError):
            configured_max = 1200
        max_tokens = min(1600, max(256, configured_max))
        content, latency_ms = ai_svc._chat_completion(
            config, messages, max_tokens=max_tokens, disable_thinking=True
        )
        content = _clean_model_text(content)
        if not content:
            raise svc.ApiError("AI 返回了空内容，请检查模型路由后重试")
        missing = _missing_headings(content)
        if missing:
            raise svc.ApiError("AI 评价缺少必要部分：" + "、".join(missing) + "，请重试", 502)
        meta.update({
            "route_id": config.get("route_id"),
            "route_name": config.get("route_name"),
            "model": config.get("model"),
            "latency_ms": latency_ms,
            "comparison": snapshot.get("comparison") or {},
        })
        done_at = now_ts()
        conn.execute(
            "UPDATE exam_archives SET evaluation_md=?, evaluation_meta_json=?, evaluation_status='done', "
            "evaluation_error='', evaluation_at=?, updated_at=? WHERE session_id=?",
            (content[:20000], json_dumps(meta), done_at, done_at, sid),
        )
        conn.commit()
    except Exception as exc:  # noqa: BLE001
        message = getattr(exc, "message", None) or str(exc) or "AI 评价生成失败"
        conn.execute(
            "UPDATE exam_archives SET evaluation_status='failed', evaluation_error=?, "
            "evaluation_meta_json=?, updated_at=? WHERE session_id=?",
            (str(message)[:500], json_dumps(meta), now_ts(), sid),
        )
        conn.commit()
    return svc.get_session(conn, sid)
