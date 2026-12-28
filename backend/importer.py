"""Markdown 资料解析、SQLite 幂等入库，以及自动化 JSON 资料包录入。"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any

from .config import FIXTURES_DIR, SOURCE_DIR
from .db import connect, json_dumps, log_import, now_ts, set_setting
from .seed import CHAPTERS

CHAPTER_NAME_TO_ID = {name: cid for cid, name, *_ in CHAPTERS}
CHAPTER_PRIORITY = {cid: prio for cid, _, prio, *_ in CHAPTERS}

# 用于在旧文件/简称中识别章节
CHAPTER_KEYWORDS = [
    (1, "计算机系统"), (2, "程序设计语言"), (3, "数据结构"), (4, "操作系统"),
    (5, "软件工程"), (6, "结构化开发"), (7, "面向对象"), (8, "算法设计与分析"),
    (9, "数据库"), (10, "网络与信息安全"), (11, "标准化与知识产权"), (12, "软件系统分析与设计"),
]

OPTION_RE = re.compile(r"(?<![A-Za-z0-9])([A-D])[.．、]\s*")
NUMBERED_RE = re.compile(r"^(\d{1,2})\.\s+(.*)$")
T_RE = re.compile(r"^\*\*T(\d+)\.\*\*\s*(.*)$")


def _rel(path: Path) -> str:
    return path.resolve().relative_to(SOURCE_DIR.resolve()).as_posix()


def _hash(text: str, length: int = 16) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:length]


def _chapter_from_text(text: str) -> list[int]:
    found: list[int] = []
    for m in re.finditer(r"第\s*0?(\d{1,2})\s*章", text):
        cid = int(m.group(1))
        if 1 <= cid <= 12 and cid not in found:
            found.append(cid)
    if found:
        return found
    for cid, kw in CHAPTER_KEYWORDS:
        if kw in text and cid not in found:
            found.append(cid)
    return found


def _chapter_from_heading(heading: str) -> int | None:
    if not heading:
        return None
    for name, cid in CHAPTER_NAME_TO_ID.items():
        if name in heading:
            return cid
    for cid, kw in CHAPTER_KEYWORDS:
        if kw in heading:
            return cid
    return None


def _clean_title(line: str) -> str:
    return re.sub(r"^#+\s*", "", line.strip()).strip("* ")


def document_kind(rel_path: str) -> str:
    parts = rel_path.split("/")
    if rel_path.endswith("README.md"):
        return "readme"
    if "日测" in parts:
        return "daily"
    if "周测" in parts:
        return "weekly"
    if "摸底测试" in parts:
        return "mock"
    if "05_真题解析" in parts:
        return "past_exam"
    if "04_学习笔记" in parts:
        return "note"
    if "07_每周总结" in parts:
        return "weekly_summary"
    return "guide"


def _summary_of(text: str, limit: int = 200) -> str:
    lines: list[str] = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or line.startswith("---"):
            continue
        if line.startswith(">"):
            line = line.lstrip("> ").strip()
        if line:
            lines.append(line)
        if len(" ".join(lines)) >= limit:
            break
    plain = " ".join(lines)
    plain = re.sub(r"[`*_#|>\[\]()]", "", plain)
    return plain[:limit]


def _first_heading(text: str, fallback: str) -> str:
    for line in text.splitlines():
        if line.startswith("# "):
            return _clean_title(line)
    return fallback


def parse_options_and_stem(body: str) -> tuple[str, list[dict[str, str]]] | None:
    """从题干（可能同行或分行带选项）中切出 A~D 选项。"""
    matches = list(OPTION_RE.finditer(body))
    chosen: list[re.Match[str]] = []
    expected = "ABCD"
    idx = 0
    for m in matches:
        if m.group(1) == expected[idx]:
            chosen.append(m)
            idx += 1
            if idx == 4:
                break
    if len(chosen) < 4:
        return None
    stem = body[: chosen[0].start(1)].strip()
    options: list[dict[str, str]] = []
    for i, m in enumerate(chosen):
        stop = chosen[i + 1].start(1) if i + 1 < len(chosen) else len(body)
        text = body[m.end():stop].strip()
        text = re.sub(r"\s*\n\s*", " ", text)
        text = re.sub(r"[ \t　]+", " ", text).strip()
        options.append({"key": m.group(1), "text": text})
    stem = re.sub(r"\s*\n\s*", " ", stem)
    stem = re.sub(r"[ \t　]+", " ", stem).strip()
    return stem, options


def _parse_answers(answer_text: str) -> dict[str, Any]:
    answers: dict[int, list[str]] = {}
    explanations: dict[int, str] = {}
    meta_chapters: dict[int, str] = {}

    for line in answer_text.splitlines():
        m = re.match(r"^(\d{1,2})\.\s*\*\*([A-D])\*\*[。.．]?\s*(.*)$", line.strip())
        if m:
            num = int(m.group(1))
            answers[num] = [m.group(2)]
            explanations[num] = m.group(3).strip()
            continue
        if not line.strip().startswith("|"):
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if not cells or all(re.fullmatch(r":?-{2,}:?", c) for c in cells if c):
            continue
        if len(cells) == 3 and cells[0].isdigit() and re.fullmatch(r"[A-D]", cells[1]):
            num = int(cells[0])
            answers[num] = [cells[1]]
            if len(cells) >= 3 and cells[2] and cells[2] not in {"章节", "题号"}:
                meta_chapters[num] = cells[2]
            continue
        for i in range(0, len(cells) - 1, 2):
            if cells[i].isdigit() and re.fullmatch(r"[A-D]", cells[i + 1]):
                answers[int(cells[i])] = [cells[i + 1]]

    # W2：`- 6：平均访问时间 ...`
    for line in answer_text.splitlines():
        m = re.match(r"^[-*]\s*(\d{1,2})\s*[：:]\s*(.+)$", line.strip())
        if m:
            num = int(m.group(1))
            if num in answers and not explanations.get(num):
                explanations[num] = m.group(2).strip()

    # W3/W4：`> 解析要点：4 题 ...；8 题 ...`
    for line in answer_text.splitlines():
        if "解析要点" not in line:
            continue
        detail = re.sub(r"^>\s*", "", line.strip())
        detail = re.sub(r"^.*?解析要点\s*[：:]\s*", "", detail)
        for seg in re.split(r"[；;]", detail):
            m = re.match(r"\s*(\d+(?:\s*/\s*\d+)*)\s*题\s*(.*)", seg)
            if not m:
                continue
            note = m.group(2).strip().rstrip("。") + "。"
            for num_s in m.group(1).split("/"):
                num = int(num_s)
                if num in answers:
                    existing = explanations.get(num, "")
                    explanations[num] = (existing + " " if existing else "") + note
    return {"answers": answers, "explanations": explanations, "chapters": meta_chapters}


def _parse_numbered_questions(text: str, fallback_chapters: list[int]) -> list[dict[str, Any]]:
    lines = text.splitlines()
    answer_start = len(lines)
    for i, line in enumerate(lines):
        if re.match(r"^#{1,6}\s*参考答案", line.strip()):
            answer_start = i
            break
    q_lines = lines[:answer_start]
    answer_text = "\n".join(lines[answer_start:])

    collected: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None
    current_heading = ""

    def flush() -> None:
        nonlocal current
        if current is None:
            return
        body = "\n".join(current["lines"]).strip()
        parsed = parse_options_and_stem(body)
        if parsed:
            stem, options = parsed
            heading_ch = _chapter_from_heading(current["heading"])
            cid = heading_ch or (fallback_chapters[0] if len(fallback_chapters) == 1 else None)
            collected.append(
                {
                    "num": current["num"],
                    "stem": stem,
                    "options": options,
                    "chapter_id": cid,
                    "section": current["heading"],
                }
            )
        current = None

    for line in q_lines:
        if line.startswith("## ") or line.startswith("### "):
            current_heading = line.lstrip("# ").strip()
        m = NUMBERED_RE.match(line)
        if m:
            num = int(m.group(1))
            if current is None or num == current["num"] + 1:
                flush()
                current = {
                    "num": num,
                    "lines": [m.group(2)],
                    "heading": current_heading,
                }
                continue
        if current is not None:
            current["lines"].append(line)
    flush()

    parsed_answers = _parse_answers(answer_text)
    out: list[dict[str, Any]] = []
    for item in collected:
        num = item["num"]
        ans = parsed_answers["answers"].get(num)
        if not ans:
            continue
        chapter_id = item["chapter_id"]
        meta_ch = parsed_answers["chapters"].get(num)
        if meta_ch:
            chapter_id = _chapter_from_heading(meta_ch) or chapter_id
        out.append(
            {
                "num": num,
                "stem": item["stem"],
                "options": item["options"],
                "chapter_id": chapter_id,
                "answer": ans,
                "explanation": parsed_answers["explanations"].get(num, ""),
                "section": item["section"],
            }
        )
    return out


def _parse_t_questions(text: str, fallback_chapters: list[int]) -> list[dict[str, Any]]:
    lines = text.splitlines()
    collected: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None
    heading = ""

    def flush() -> None:
        nonlocal current
        if current is None:
            return
        body = "\n".join(current["lines"]).strip()
        ans_m = re.search(r"\*\*参考答案\*\*\s*[：:]\s*([A-D])[。.．]?\s*(.*)", body)
        if not ans_m:
            current = None
            return
        q_part = body[: ans_m.start()].strip()
        parsed = parse_options_and_stem(q_part)
        if parsed:
            stem, options = parsed
            explanation = ans_m.group(2).strip()
            rest = body[ans_m.end():].strip()
            if rest:
                explanation = (explanation + "\n" + rest).strip()
            explanation = explanation.replace("**考点**：", "考点：").replace("**考点**:", "考点：")
            collected.append(
                {
                    "num": current["num"],
                    "stem": stem,
                    "options": options,
                    "chapter_id": _chapter_from_heading(current["heading"])
                    or (fallback_chapters[0] if len(fallback_chapters) == 1 else None),
                    "answer": [ans_m.group(1)],
                    "explanation": explanation,
                    "section": current["heading"],
                }
            )
        current = None

    for line in lines:
        if line.startswith("## "):
            heading = line.lstrip("# ").strip()
        m = T_RE.match(line)
        if m:
            flush()
            current = {"num": int(m.group(1)), "lines": [m.group(2)], "heading": heading}
        elif current is not None:
            current["lines"].append(line)
    flush()
    return collected


def parse_test_markdown(text: str, fallback_chapters: list[int]) -> list[dict[str, Any]]:
    if re.search(r"^\*\*T\d+\.\*\*", text, re.M):
        return _parse_t_questions(text, fallback_chapters)
    return _parse_numbered_questions(text, fallback_chapters)


def _parse_knowledge_points(text: str, doc_uid: str) -> list[dict[str, Any]]:
    lines = text.splitlines()
    heads: list[tuple[int, int, str]] = []
    for idx, line in enumerate(lines):
        m = re.match(r"^(#{2,3})\s+(.+?)\s*$", line)
        if m:
            heads.append((idx, len(m.group(1)), m.group(2).strip()))
    out: list[dict[str, Any]] = []
    for pos, (line_no, level, title) in enumerate(heads):
        end = len(lines)
        for j in range(pos + 1, len(heads)):
            if heads[j][1] <= level:
                end = heads[j][0]
                break
        body = "\n".join(lines[line_no + 1:end]).strip()
        if not body or body.strip("-— "):
            content_ok = bool(body)
        else:
            content_ok = False
        if not content_ok:
            continue
        summary = _summary_of(body, 180)
        out.append(
            {
                "uid": f"kp:{doc_uid}:{pos + 1:03d}",
                "title": title,
                "content": body,
                "summary": summary,
                "tags": ["笔记", title.split("：")[0][:20]],
                "importance": "high" if "【考点】" in body else "normal",
            }
        )
    return out


def _upsert_document(conn: sqlite3.Connection, rel_path: str, kind: str, text: str, fallback_title: str) -> tuple[int, str, bool]:
    uid = f"doc:{_hash(rel_path, 16)}"
    title = _first_heading(text, fallback_title)
    chapters = _chapter_from_text(text) or _chapter_from_text(rel_path)
    chapter_id = chapters[0] if len(chapters) == 1 else None
    ts = now_ts()
    summary = _summary_of(text)
    tags = [kind]
    existing = conn.execute("SELECT id,user_modified FROM documents WHERE uid=?", (uid,)).fetchone()
    if existing:
        if existing["user_modified"]:
            return existing["id"], uid, False
        conn.execute(
            "UPDATE documents SET doc_type=?,title=?,chapter_id=?,source_path=?,content_md=?,summary=?,tags_json=?,"
            "source_hash=?,imported_at=?,updated_at=?,archived=0 WHERE uid=?",
            (kind, title, chapter_id, rel_path, text, summary, json_dumps(tags), _hash(text, 64), ts, ts, uid),
        )
        return existing["id"], uid, False
    cur = conn.execute(
        "INSERT INTO documents(uid,doc_type,title,chapter_id,source_path,content_md,summary,tags_json,source_hash,"
        "imported_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
        (uid, kind, title, chapter_id, rel_path, text, summary, json_dumps(tags), _hash(text, 64), ts, ts),
    )
    return cur.lastrowid, uid, True


def _upsert_question(conn: sqlite3.Connection, uid: str, data: dict[str, Any]) -> tuple[int, bool]:
    ts = now_ts()
    existing = conn.execute("SELECT id,user_modified FROM questions WHERE uid=?", (uid,)).fetchone()
    if existing:
        if existing["user_modified"]:
            return existing["id"], False
        conn.execute(
            "UPDATE questions SET chapter_id=?,question_type=?,stem=?,options_json=?,answer_json=?,explanation=?,"
            "difficulty=?,importance=?,source_type=?,source_name=?,source_path=?,source_order=?,tags_json=?,"
            "score=?,active=1,updated_at=? WHERE uid=?",
            (
                data.get("chapter_id"), data.get("question_type", "single"), data["stem"],
                json_dumps(data.get("options", [])), json_dumps({"answers": data.get("answer", [])}),
                data.get("explanation", ""), data.get("difficulty", 2), data.get("importance", "normal"),
                data.get("source_type", "user"), data.get("source_name", ""), data.get("source_path", ""),
                data.get("source_order", 0), json_dumps(data.get("tags", [])), data.get("score", 1), ts, uid,
            ),
        )
        return existing["id"], False
    cur = conn.execute(
        "INSERT INTO questions(uid,chapter_id,question_type,stem,options_json,answer_json,explanation,difficulty,"
        "importance,source_type,source_name,source_path,source_order,tags_json,score,created_at,updated_at) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            uid, data.get("chapter_id"), data.get("question_type", "single"), data["stem"],
            json_dumps(data.get("options", [])), json_dumps({"answers": data.get("answer", [])}),
            data.get("explanation", ""), data.get("difficulty", 2), data.get("importance", "normal"),
            data.get("source_type", "user"), data.get("source_name", ""), data.get("source_path", ""),
            data.get("source_order", 0), json_dumps(data.get("tags", [])), data.get("score", 1), ts, ts,
        ),
    )
    return cur.lastrowid, True


def _upsert_paper(conn: sqlite3.Connection, uid: str, meta: dict[str, Any], question_ids: list[int]) -> tuple[int, bool]:
    ts = now_ts()
    existing = conn.execute("SELECT id FROM papers WHERE uid=?", (uid,)).fetchone()
    if existing:
        paper_id = existing["id"]
        conn.execute(
            "UPDATE papers SET title=?,paper_type=?,chapter_id=?,description=?,default_minutes=?,source_path=?,updated_at=? WHERE id=?",
            (meta["title"], meta["paper_type"], meta.get("chapter_id"), meta.get("description", ""),
             meta.get("default_minutes", 0), meta.get("source_path", ""), ts, paper_id),
        )
        conn.execute("DELETE FROM paper_questions WHERE paper_id=?", (paper_id,))
        created = False
    else:
        cur = conn.execute(
            "INSERT INTO papers(uid,title,paper_type,chapter_id,description,default_minutes,source_path,created_at,updated_at) "
            "VALUES(?,?,?,?,?,?,?,?,?)",
            (uid, meta["title"], meta["paper_type"], meta.get("chapter_id"), meta.get("description", ""),
             meta.get("default_minutes", 0), meta.get("source_path", ""), ts, ts),
        )
        paper_id = cur.lastrowid
        created = True
    for pos, qid in enumerate(question_ids, start=1):
        conn.execute(
            "INSERT OR IGNORE INTO paper_questions(paper_id,question_id,position) VALUES(?,?,?)",
            (paper_id, qid, pos),
        )
    return paper_id, created


def import_all(
    conn: sqlite3.Connection | None = None,
    source_dir: Path | None = None,
    extra_files: list[Path] | None = None,
) -> dict[str, Any]:
    """扫描源目录 Markdown 并幂等入库；返回汇总统计。"""
    own_conn = conn is None
    if conn is None:
        conn = connect()
    src = Path(source_dir or SOURCE_DIR)
    stats: dict[str, Any] = {
        "documents": 0, "documents_created": 0, "knowledge_points": 0, "knowledge_points_created": 0,
        "questions": 0, "questions_created": 0, "papers": 0, "papers_created": 0, "errors": [],
    }
    try:
        entries: list[tuple[Path, str]] = []
        for path in sorted(src.rglob("*.md")):
            entries.append((path, path.resolve().relative_to(src.resolve()).as_posix()))
        seen = {rel for _, rel in entries}
        for raw_path in extra_files or []:
            path = Path(raw_path).resolve()
            try:
                rel = path.relative_to(src.resolve()).as_posix()
            except ValueError:
                rel = f"imports/{_hash(str(path), 8)}_{path.name}"
            if rel not in seen:
                entries.append((path, rel))
                seen.add(rel)
        for path, rel in entries:
            kind = document_kind(rel)
            text = path.read_text(encoding="utf-8-sig")
            fallback_title = path.stem
            doc_id, doc_uid, created = _upsert_document(conn, rel, kind, text, fallback_title)
            stats["documents"] += 1
            stats["documents_created"] += int(created)

            if kind == "note":
                existing = {
                    r["uid"]: r["user_modified"]
                    for r in conn.execute("SELECT uid,user_modified FROM knowledge_points WHERE document_id=?", (doc_id,))
                }
                kps = _parse_knowledge_points(text, doc_uid)
                kept: set[str] = set()
                for kp in kps:
                    kept.add(kp["uid"])
                    row = conn.execute("SELECT id,user_modified FROM knowledge_points WHERE uid=?", (kp["uid"],)).fetchone()
                    ts = now_ts()
                    if row:
                        if row["user_modified"]:
                            continue
                        conn.execute(
                            "UPDATE knowledge_points SET chapter_id=?,title=?,content=?,summary=?,tags_json=?,importance=?,"
                            "archived=0,updated_at=? WHERE id=?",
                            (_chapter_from_text(rel)[0] if _chapter_from_text(rel) else None, kp["title"], kp["content"],
                             kp["summary"], json_dumps(kp["tags"]), kp["importance"], ts, row["id"]),
                        )
                    else:
                        conn.execute(
                            "INSERT INTO knowledge_points(uid,chapter_id,document_id,title,content,summary,tags_json,"
                            "importance,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                            (kp["uid"], _chapter_from_text(rel)[0] if _chapter_from_text(rel) else None, doc_id,
                             kp["title"], kp["content"], kp["summary"], json_dumps(kp["tags"]), kp["importance"], ts, ts),
                        )
                        stats["knowledge_points_created"] += 1
                    stats["knowledge_points"] += 1
                # 归档源文件中已消失、且用户未手动修改的知识点
                for old_uid, modified in existing.items():
                    if old_uid not in kept and not modified:
                        conn.execute("UPDATE knowledge_points SET archived=1,updated_at=? WHERE uid=?", (now_ts(), old_uid))

            if kind in {"daily", "weekly", "mock", "past_exam"}:
                try:
                    test_title = _first_heading(text, path.stem)
                    fallback_chapters = _chapter_from_text(test_title) or _chapter_from_text(rel)
                    parsed = parse_test_markdown(text, fallback_chapters)
                    qids: list[int] = []
                    for q in parsed:
                        q_uid = f"q:{_hash(rel, 12)}:{q['num']:03d}"
                        tags = [kind, q.get("section", "")] if q.get("section") else [kind]
                        tags = [t for t in tags if t]
                        data = {
                            "chapter_id": q["chapter_id"], "question_type": "single", "stem": q["stem"],
                            "options": q["options"], "answer": q["answer"], "explanation": q.get("explanation", ""),
                            "difficulty": 2, "importance": "high" if kind == "past_exam" else "normal",
                            "source_type": kind, "source_name": test_title, "source_path": rel,
                            "source_order": q["num"], "tags": tags, "score": 1,
                        }
                        qid, q_created = _upsert_question(conn, q_uid, data)
                        qids.append(qid)
                        stats["questions"] += 1
                        stats["questions_created"] += int(q_created)
                    meta = {
                        "title": test_title, "paper_type": kind, "chapter_id": parsed[0]["chapter_id"] if parsed and len({p["chapter_id"] for p in parsed}) == 1 else None,
                        "description": _summary_of(text, 240), "default_minutes": {"daily": 30, "weekly": 60, "mock": 60, "past_exam": 20}.get(kind, 0),
                        "source_path": rel,
                    }
                    _, paper_created = _upsert_paper(conn, f"paper:{_hash(rel, 16)}", meta, qids)
                    stats["papers"] += 1
                    stats["papers_created"] += int(paper_created)
                except Exception as exc:  # 单份测试解析失败不影响其余文件
                    msg = f"{rel}: {type(exc).__name__}: {exc}"
                    stats["errors"].append(msg)
                    log_import(conn, rel, kind, "error", {"error": msg}, msg)
        set_setting(conn, "plan_dirty", "1")
        conn.commit()
        log_import(conn, str(src), "import_all", "ok" if not stats["errors"] else "partial", stats)
        conn.commit()
    finally:
        if own_conn:
            conn.close()
    return stats


# ---------- 自动化结构化资料包（JSON） ----------

def _gen_uid(prefix: str, seed_text: str) -> str:
    return f"{prefix}:{_hash(seed_text, 16)}"


def _normalize_answer(answer: Any) -> list[str]:
    if isinstance(answer, list):
        return [str(x).strip() for x in answer if str(x).strip()]
    if answer is None:
        return []
    return [str(answer).strip()]


def _normalize_options(options: Any) -> list[dict[str, str]]:
    if isinstance(options, dict):
        return [{"key": str(k), "text": str(v)} for k, v in options.items()]
    out = []
    for item in options or []:
        if isinstance(item, dict):
            out.append({"key": str(item.get("key", "")), "text": str(item.get("text", ""))})
        elif isinstance(item, str):
            out.append({"key": chr(65 + len(out)), "text": item})
    return sorted(out, key=lambda o: o["key"])


def ingest_bundle(bundle: dict[str, Any], conn: sqlite3.Connection | None = None, source_label: str = "bundle") -> dict[str, Any]:
    """接受自动化任务生成的 JSON 资料包，按 uid 幂等写入题库、笔记、知识点、计划。"""
    own_conn = conn is None
    if conn is None:
        conn = connect()
    stats: dict[str, Any] = {"documents": 0, "knowledge_points": 0, "questions": 0, "papers": 0, "plans": 0, "tasks": 0, "errors": []}
    ts = now_ts()
    try:
        question_uids: list[str] = []
        for i, q in enumerate(bundle.get("questions", []) or []):
            try:
                stem = str(q.get("stem") or "").strip()
                if not stem:
                    continue
                options = _normalize_options(q.get("options"))
                answer = _normalize_answer(q.get("answer"))
                qtype = str(q.get("question_type") or ("single" if options else ("short" if not options else "single")))
                uid = str(q.get("uid") or _gen_uid("q-auto", stem + json.dumps(options, ensure_ascii=False) + str(answer)))
                data = {
                    "chapter_id": q.get("chapter_id"), "question_type": qtype, "stem": stem, "options": options,
                    "answer": answer, "explanation": str(q.get("explanation") or ""), "difficulty": int(q.get("difficulty") or 2),
                    "importance": str(q.get("importance") or "normal"), "source_type": str(q.get("source_type") or "auto"),
                    "source_name": str(q.get("source_name") or bundle.get("title") or ""), "source_path": str(q.get("source_path") or source_label),
                    "source_order": int(q.get("source_order") or i + 1), "tags": [str(t) for t in (q.get("tags") or ["自动生成"])],
                    "score": float(q.get("score") or 1),
                }
                qid, created = _upsert_question(conn, uid, data)
                question_uids.append(uid)
                stats["questions"] += 1
            except Exception as exc:
                stats["errors"].append(f"question[{i}]: {type(exc).__name__}: {exc}")
        for i, doc in enumerate(bundle.get("documents", []) or []):
            try:
                rel = str(doc.get("source_path") or f"{source_label}#doc-{i + 1}")
                uid = str(doc.get("uid") or _gen_uid("doc-auto", rel + str(doc.get("title", "")) + str(doc.get("content_md", ""))[:200]))
                title = str(doc.get("title") or f"资料 {i + 1}")
                content_md = str(doc.get("content_md") or doc.get("content") or "")
                existing = conn.execute("SELECT id,user_modified FROM documents WHERE uid=?", (uid,)).fetchone()
                if existing and existing["user_modified"]:
                    continue
                chapter_id = doc.get("chapter_id")
                if chapter_id is None:
                    chs = _chapter_from_text(title + rel)
                    chapter_id = chs[0] if len(chs) == 1 else None
                if existing:
                    conn.execute(
                        "UPDATE documents SET doc_type=?,title=?,chapter_id=?,content_md=?,summary=?,tags_json=?,updated_at=?,archived=0 WHERE id=?",
                        (str(doc.get("doc_type") or "other"), title, chapter_id, content_md, _summary_of(content_md),
                         json_dumps(doc.get("tags") or []), ts, existing["id"]),
                    )
                else:
                    conn.execute(
                        "INSERT INTO documents(uid,doc_type,title,chapter_id,source_path,content_md,summary,tags_json,source_hash,imported_at,updated_at) "
                        "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                        (uid, str(doc.get("doc_type") or "other"), title, chapter_id, rel, content_md, _summary_of(content_md),
                         json_dumps(doc.get("tags") or []), _hash(content_md, 64), ts, ts),
                    )
                stats["documents"] += 1
            except Exception as exc:
                stats["errors"].append(f"document[{i}]: {type(exc).__name__}: {exc}")
        for i, kp in enumerate(bundle.get("knowledge_points", []) or []):
            try:
                title = str(kp.get("title") or "").strip()
                if not title:
                    continue
                uid = str(kp.get("uid") or _gen_uid("kp-auto", title + str(kp.get("chapter_id", "")) + str(kp.get("content", ""))[:120]))
                existing = conn.execute("SELECT id,user_modified FROM knowledge_points WHERE uid=?", (uid,)).fetchone()
                if existing and existing["user_modified"]:
                    continue
                content = str(kp.get("content") or "")
                if existing:
                    conn.execute(
                        "UPDATE knowledge_points SET chapter_id=?,title=?,content=?,summary=?,tags_json=?,importance=?,updated_at=?,archived=0 WHERE id=?",
                        (kp.get("chapter_id"), title, content, str(kp.get("summary") or _summary_of(content, 180)),
                         json_dumps(kp.get("tags") or []), str(kp.get("importance") or "normal"), ts, existing["id"]),
                    )
                else:
                    conn.execute(
                        "INSERT INTO knowledge_points(uid,chapter_id,title,content,summary,tags_json,importance,created_at,updated_at) "
                        "VALUES(?,?,?,?,?,?,?,?,?)",
                        (uid, kp.get("chapter_id"), title, content, str(kp.get("summary") or _summary_of(content, 180)),
                         json_dumps(kp.get("tags") or []), str(kp.get("importance") or "normal"), ts, ts),
                    )
                stats["knowledge_points"] += 1
            except Exception as exc:
                stats["errors"].append(f"knowledge_point[{i}]: {type(exc).__name__}: {exc}")
        for i, paper in enumerate(bundle.get("papers", []) or []):
            try:
                title = str(paper.get("title") or f"自动生成测试 {i + 1}")
                uid = str(paper.get("uid") or _gen_uid("paper-auto", title + str(paper.get("source_path", ""))))
                qids: list[int] = []
                for qu in paper.get("question_uids") or []:
                    row = conn.execute("SELECT id FROM questions WHERE uid=?", (str(qu),)).fetchone()
                    if row:
                        qids.append(row["id"])
                for qid in paper.get("question_ids") or []:
                    row = conn.execute("SELECT id FROM questions WHERE id=?", (int(qid),)).fetchone()
                    if row:
                        qids.append(row["id"])
                meta = {
                    "title": title, "paper_type": str(paper.get("paper_type") or "auto"), "chapter_id": paper.get("chapter_id"),
                    "description": str(paper.get("description") or ""), "default_minutes": int(paper.get("default_minutes") or 0),
                    "source_path": str(paper.get("source_path") or source_label),
                }
                _upsert_paper(conn, uid, meta, qids)
                stats["papers"] += 1
            except Exception as exc:
                stats["errors"].append(f"paper[{i}]: {type(exc).__name__}: {exc}")
        for i, plan in enumerate(bundle.get("plans", []) or []):
            try:
                title = str(plan.get("title") or f"自动计划 {i + 1}")
                uid = str(plan.get("uid") or _gen_uid("plan-auto", title + str(plan.get("start_date", "")) + str(plan.get("end_date", ""))))
                existing_plan = conn.execute("SELECT * FROM study_plans WHERE uid=?", (uid,)).fetchone()
                cur_plan = dict(existing_plan) if existing_plan else {}
                start_date = str(plan.get("start_date") or cur_plan.get("start_date") or "")
                end_date = str(plan.get("end_date") or cur_plan.get("end_date") or "")
                if not start_date or not end_date:
                    raise ValueError("新建 plan 需要 start_date 与 end_date")
                if existing_plan:
                    plan_id = int(existing_plan["id"])
                    conn.execute(
                        "UPDATE study_plans SET title=?,description=?,start_date=?,end_date=?,status=?,source=?,updated_at=? WHERE id=?",
                        (str(plan.get("title") or cur_plan.get("title") or title),
                         str(plan.get("description")) if "description" in plan else str(cur_plan.get("description") or ""),
                         start_date, end_date,
                         str(plan.get("status") or cur_plan.get("status") or "active"),
                         str(plan.get("source") or cur_plan.get("source") or "automation"), ts, plan_id),
                    )
                else:
                    cur = conn.execute(
                        "INSERT INTO study_plans(uid,title,description,start_date,end_date,status,source,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?)",
                        (uid, title, str(plan.get("description") or ""), start_date, end_date,
                         str(plan.get("status") or "active"), str(plan.get("source") or "automation"), ts, ts),
                    )
                    plan_id = cur.lastrowid
                next_phase_order = conn.execute(
                    "SELECT COALESCE(MAX(sort_order),0)+1 AS n FROM study_phases WHERE plan_id=?", (plan_id,)
                ).fetchone()["n"]
                for phase in plan.get("phases", []) or []:
                    pname_in = str(phase.get("name") or "").strip()
                    puid = str(phase.get("uid") or _gen_uid("phase-auto", uid + pname_in))
                    ex_phase = conn.execute("SELECT * FROM study_phases WHERE uid=?", (puid,)).fetchone()
                    if ex_phase is None and pname_in:
                        ex_phase = conn.execute(
                            "SELECT * FROM study_phases WHERE plan_id=? AND name=?", (plan_id, pname_in)
                        ).fetchone()
                    cur_phase = dict(ex_phase) if ex_phase else {}
                    pname = pname_in or str(cur_phase.get("name") or f"阶段 {next_phase_order}")
                    pstart = str(phase.get("start_date") or cur_phase.get("start_date") or start_date)
                    pend = str(phase.get("end_date") or cur_phase.get("end_date") or end_date)
                    pgoal = str(phase.get("goal")) if "goal" in phase else str(cur_phase.get("goal") or "")
                    if ex_phase:
                        phase_id = int(ex_phase["id"])
                        porder = int(phase.get("sort_order")) if phase.get("sort_order") is not None else int(cur_phase.get("sort_order") or next_phase_order)
                        if isinstance(phase.get("criteria"), dict):
                            conn.execute(
                                "UPDATE study_phases SET plan_id=?,name=?,start_date=?,end_date=?,goal=?,sort_order=?,criteria_json=? WHERE id=?",
                                (plan_id, pname, pstart, pend, pgoal, porder, json_dumps(phase["criteria"]), phase_id),
                            )
                        else:
                            conn.execute(
                                "UPDATE study_phases SET plan_id=?,name=?,start_date=?,end_date=?,goal=?,sort_order=? WHERE id=?",
                                (plan_id, pname, pstart, pend, pgoal, porder, phase_id),
                            )
                    else:
                        if phase.get("sort_order") is not None:
                            porder = int(phase["sort_order"])
                        else:
                            porder = next_phase_order
                            next_phase_order += 1
                        pcriteria = json_dumps(phase["criteria"]) if isinstance(phase.get("criteria"), dict) else "{}"
                        cur = conn.execute(
                            "INSERT INTO study_phases(plan_id,uid,name,start_date,end_date,goal,sort_order,criteria_json) VALUES(?,?,?,?,?,?,?,?)",
                            (plan_id, puid, pname, pstart, pend, pgoal, porder, pcriteria),
                        )
                        phase_id = cur.lastrowid
                    for task in phase.get("tasks", []) or []:
                        ttitle = str(task.get("title") or "").strip()
                        if not ttitle:
                            continue
                        tuid = str(task.get("uid") or _gen_uid("task-auto", uid + puid + ttitle + str(task.get("task_date", ""))))
                        ex_task = conn.execute("SELECT * FROM plan_tasks WHERE uid=?", (tuid,)).fetchone()
                        cur_task = dict(ex_task) if ex_task else {}
                        next_task_order = conn.execute(
                            "SELECT COALESCE(MAX(sort_order),0)+1 AS n FROM plan_tasks WHERE plan_id=? AND phase_id=?",
                            (plan_id, phase_id),
                        ).fetchone()["n"]
                        tdate = str(task.get("task_date") or cur_task.get("task_date") or start_date)
                        tdue = str(task.get("due_date") or task.get("task_date") or cur_task.get("due_date") or tdate)
                        ttype = str(task.get("task_type") or cur_task.get("task_type") or "study")
                        tdesc = str(task.get("description")) if "description" in task else str(cur_task.get("description") or "")
                        tchapter = task.get("chapter_id") if "chapter_id" in task else cur_task.get("chapter_id")
                        tpriority = str(task.get("priority") or cur_task.get("priority") or "normal")
                        tminutes = int(task.get("estimated_minutes")) if task.get("estimated_minutes") is not None else int(cur_task.get("estimated_minutes") or 0)
                        tstatus = str(task.get("status") or cur_task.get("status") or "pending")
                        torder = int(task.get("sort_order")) if task.get("sort_order") is not None else (int(cur_task.get("sort_order")) if cur_task else next_task_order)
                        trule = json_dumps(task["rule"]) if isinstance(task.get("rule"), dict) else (cur_task.get("rule_json") or "{}")
                        if ex_task:
                            conn.execute(
                                "UPDATE plan_tasks SET plan_id=?,phase_id=?,title=?,description=?,task_date=?,due_date=?,task_type=?,"
                                "chapter_id=?,priority=?,estimated_minutes=?,status=?,sort_order=?,updated_at=?,rule_json=? WHERE id=?",
                                (plan_id, phase_id, ttitle, tdesc, tdate, tdue, ttype, tchapter, tpriority, tminutes,
                                 tstatus, torder, ts, trule, ex_task["id"]),
                            )
                        else:
                            conn.execute(
                                "INSERT INTO plan_tasks(plan_id,phase_id,uid,title,description,task_date,due_date,task_type,chapter_id,priority,"
                                "estimated_minutes,status,sort_order,source,created_at,updated_at,rule_json) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                                (plan_id, phase_id, tuid, ttitle, tdesc, tdate, tdue, ttype, tchapter, tpriority, tminutes,
                                 tstatus, torder, str(task.get("source") or "automation"), ts, ts, trule),
                            )
                        stats["tasks"] += 1
                stats["plans"] += 1
            except Exception as exc:
                stats["errors"].append(f"plan[{i}]: {type(exc).__name__}: {exc}")
        set_setting(conn, "plan_dirty", "1")
        conn.commit()
        log_import(conn, source_label, "bundle", "ok" if not stats["errors"] else "partial", stats)
        conn.commit()
    except Exception:
        if own_conn:
            conn.rollback()
        raise
    finally:
        if own_conn:
            conn.close()
    return stats


def import_bundle_dir(
    conn: sqlite3.Connection | None = None,
    bundle_dir: str | Path | None = None,
    source_label: str = "automation",
) -> dict[str, Any]:
    """扫描自动化计划目录中的 JSON 资料包，按文件名顺序幂等入库。

    默认目录为 `软件设计师备考/08_自动化计划`。`--sync` 会同时同步 Markdown
    与这里的 JSON 资料包，因此定时任务每次执行都可以自动补充计划、阶段、
    任务、题目、知识点与学习资料。
    """
    own_conn = conn is None
    if conn is None:
        conn = connect()
    src = Path(bundle_dir) if bundle_dir else (SOURCE_DIR / "08_自动化计划")
    stats: dict[str, Any] = {
        "bundles": 0, "files": [], "documents": 0, "knowledge_points": 0,
        "questions": 0, "papers": 0, "plans": 0, "tasks": 0, "errors": [],
    }
    try:
        if not src.exists():
            return stats
        paths = sorted(p for p in src.rglob("*.json") if p.is_file())
        for path in paths:
            rel = path.relative_to(src).as_posix()
            try:
                raw = path.read_text(encoding="utf-8-sig").lstrip("\ufeff")
                bundle = json.loads(raw)
                if isinstance(bundle, dict) and isinstance(bundle.get("bundle"), dict):
                    bundle = bundle["bundle"]
                if not isinstance(bundle, dict):
                    raise ValueError("资料包必须是 JSON 对象")
                res = ingest_bundle(bundle, conn, f"{source_label}/{rel}")
                for key in ("documents", "knowledge_points", "questions", "papers", "plans", "tasks"):
                    stats[key] += int(res.get(key, 0))
                stats["errors"].extend(f"{rel}: {e}" for e in (res.get("errors") or []))
                stats["bundles"] += 1
                stats["files"].append(rel)
            except Exception as exc:  # 单个资料包失败不影响其他文件
                stats["errors"].append(f"{rel}: {type(exc).__name__}: {exc}")
        return stats
    finally:
        if own_conn:
            conn.close()


# ---------- 仓库内置离线演示 fixtures ----------

def fixtures_path() -> Path:
    """演示资料包路径：`STUDY_FIXTURES_PATH` 优先，否则为 `fixtures/demo_bundle.json`。"""
    override = os.environ.get("STUDY_FIXTURES_PATH", "").strip()
    return Path(override) if override else FIXTURES_DIR / "demo_bundle.json"


def import_fixtures(
    conn: sqlite3.Connection | None = None,
    path: str | Path | None = None,
    source_label: str = "fixtures",
) -> dict[str, Any]:
    """导入仓库自带的离线演示资料包，按稳定 uid 幂等入库。

    资料包与 ``ingest_bundle`` 使用同一 JSON 结构。默认读取
    ``fixtures/demo_bundle.json``（可用 ``STUDY_FIXTURES_PATH`` 或 ``path`` 覆盖），
    并以 ``fixtures/demo_bundle.json`` 作为来源标签记录到 import_logs。
    返回值与 ``ingest_bundle`` 相同，另附 ``fixture`` 字段记录实际读取的文件路径。
    """
    own_conn = conn is None
    fixture_file = Path(path) if path is not None else fixtures_path()
    raw = fixture_file.read_text(encoding="utf-8-sig").lstrip("\ufeff")
    bundle = json.loads(raw)
    if isinstance(bundle, dict) and isinstance(bundle.get("bundle"), dict):
        bundle = bundle["bundle"]
    if not isinstance(bundle, dict):
        raise ValueError(f"fixtures 资料包必须是 JSON 对象：{fixture_file}")
    # 默认来源标签为 fixtures/demo_bundle.json；自定义 source_label 作为前缀并补上文件名。
    label = (source_label or "fixtures").strip().rstrip("/") or "fixtures"
    if not label.endswith(".json"):
        label = f"{label}/{fixture_file.name}"
    if own_conn:
        conn = connect()
    try:
        stats = ingest_bundle(bundle, conn, source_label=label)
        stats["fixture"] = fixture_file.as_posix()
        return stats
    finally:
        if own_conn:
            conn.close()
