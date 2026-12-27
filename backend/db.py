"""SQLite 连接、建表与通用工具。"""
from __future__ import annotations

import json
import sqlite3
from datetime import date, datetime
from pathlib import Path
from typing import Any

from .config import DB_PATH

SCHEMA_SQL = r"""
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS chapters (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    priority TEXT NOT NULL DEFAULT 'P1',
    weight TEXT NOT NULL DEFAULT '',
    description TEXT NOT NULL DEFAULT '',
    sort_order INTEGER NOT NULL,
    notes_completed INTEGER NOT NULL DEFAULT 0,
    notes_completed_at TEXT
);

CREATE TABLE IF NOT EXISTS documents (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    uid TEXT NOT NULL UNIQUE,
    doc_type TEXT NOT NULL DEFAULT 'other',
    title TEXT NOT NULL,
    chapter_id INTEGER REFERENCES chapters(id) ON DELETE SET NULL,
    source_path TEXT NOT NULL DEFAULT '',
    content_md TEXT NOT NULL DEFAULT '',
    summary TEXT NOT NULL DEFAULT '',
    tags_json TEXT NOT NULL DEFAULT '[]',
    source_hash TEXT NOT NULL DEFAULT '',
    imported_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    archived INTEGER NOT NULL DEFAULT 0,
    user_modified INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS knowledge_points (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    uid TEXT NOT NULL UNIQUE,
    chapter_id INTEGER REFERENCES chapters(id) ON DELETE SET NULL,
    document_id INTEGER REFERENCES documents(id) ON DELETE SET NULL,
    title TEXT NOT NULL,
    content TEXT NOT NULL DEFAULT '',
    summary TEXT NOT NULL DEFAULT '',
    tags_json TEXT NOT NULL DEFAULT '[]',
    importance TEXT NOT NULL DEFAULT 'normal',
    mastery_status TEXT NOT NULL DEFAULT 'not_started',
    last_viewed_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    archived INTEGER NOT NULL DEFAULT 0,
    user_modified INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS questions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    uid TEXT NOT NULL UNIQUE,
    chapter_id INTEGER REFERENCES chapters(id) ON DELETE SET NULL,
    question_type TEXT NOT NULL DEFAULT 'single',
    stem TEXT NOT NULL,
    options_json TEXT NOT NULL DEFAULT '[]',
    answer_json TEXT NOT NULL DEFAULT '{}',
    explanation TEXT NOT NULL DEFAULT '',
    difficulty INTEGER NOT NULL DEFAULT 2,
    importance TEXT NOT NULL DEFAULT 'normal',
    source_type TEXT NOT NULL DEFAULT 'user',
    source_name TEXT NOT NULL DEFAULT '',
    source_path TEXT NOT NULL DEFAULT '',
    source_order INTEGER NOT NULL DEFAULT 0,
    tags_json TEXT NOT NULL DEFAULT '[]',
    score REAL NOT NULL DEFAULT 1,
    active INTEGER NOT NULL DEFAULT 1,
    user_modified INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS quiz_sessions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    paper_id INTEGER REFERENCES papers(id) ON DELETE SET NULL,
    task_id INTEGER REFERENCES plan_tasks(id) ON DELETE SET NULL,
    title TEXT NOT NULL,
    mode TEXT NOT NULL DEFAULT 'practice',
    status TEXT NOT NULL DEFAULT 'in_progress',
    total_questions INTEGER NOT NULL DEFAULT 0,
    total_score REAL NOT NULL DEFAULT 0,
    earned_score REAL NOT NULL DEFAULT 0,
    objective_count INTEGER NOT NULL DEFAULT 0,
    objective_correct INTEGER NOT NULL DEFAULT 0,
    subjective_count INTEGER NOT NULL DEFAULT 0,
    started_at TEXT NOT NULL,
    submitted_at TEXT,
    completed_at TEXT,
    time_spent_seconds INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS papers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    uid TEXT NOT NULL UNIQUE,
    title TEXT NOT NULL,
    paper_type TEXT NOT NULL DEFAULT 'custom',
    chapter_id INTEGER REFERENCES chapters(id) ON DELETE SET NULL,
    description TEXT NOT NULL DEFAULT '',
    default_minutes INTEGER NOT NULL DEFAULT 0,
    source_path TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS paper_questions (
    paper_id INTEGER NOT NULL REFERENCES papers(id) ON DELETE CASCADE,
    question_id INTEGER NOT NULL REFERENCES questions(id) ON DELETE CASCADE,
    position INTEGER NOT NULL,
    PRIMARY KEY (paper_id, question_id)
);

CREATE TABLE IF NOT EXISTS session_questions (
    session_id INTEGER NOT NULL REFERENCES quiz_sessions(id) ON DELETE CASCADE,
    question_id INTEGER NOT NULL REFERENCES questions(id) ON DELETE CASCADE,
    position INTEGER NOT NULL,
    PRIMARY KEY (session_id, question_id)
);

CREATE TABLE IF NOT EXISTS attempts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id INTEGER NOT NULL REFERENCES quiz_sessions(id) ON DELETE CASCADE,
    question_id INTEGER NOT NULL REFERENCES questions(id) ON DELETE CASCADE,
    user_answer_json TEXT NOT NULL DEFAULT 'null',
    is_correct INTEGER,
    score REAL NOT NULL DEFAULT 0,
    max_score REAL NOT NULL DEFAULT 1,
    auto_graded INTEGER NOT NULL DEFAULT 1,
    self_score REAL,
    self_comment TEXT NOT NULL DEFAULT '',
    answered_at TEXT NOT NULL,
    graded_at TEXT,
    UNIQUE(session_id, question_id)
);

CREATE TABLE IF NOT EXISTS wrong_book (
    question_id INTEGER PRIMARY KEY REFERENCES questions(id) ON DELETE CASCADE,
    reason TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'pending',
    stage INTEGER NOT NULL DEFAULT 0,
    review_count INTEGER NOT NULL DEFAULT 0,
    correct_streak INTEGER NOT NULL DEFAULT 0,
    added_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    last_reviewed_at TEXT,
    next_review_at TEXT,
    mastered_at TEXT,
    source TEXT NOT NULL DEFAULT 'auto',
    last_review_session_id INTEGER
);

CREATE TABLE IF NOT EXISTS study_plans (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    uid TEXT NOT NULL UNIQUE,
    title TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    start_date TEXT NOT NULL,
    end_date TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'active',
    source TEXT NOT NULL DEFAULT 'manual',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS study_phases (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    plan_id INTEGER NOT NULL REFERENCES study_plans(id) ON DELETE CASCADE,
    uid TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    start_date TEXT NOT NULL,
    end_date TEXT NOT NULL,
    goal TEXT NOT NULL DEFAULT '',
    sort_order INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'pending',
    criteria_json TEXT NOT NULL DEFAULT '{}',
    completed_at TEXT
);

CREATE TABLE IF NOT EXISTS plan_tasks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    plan_id INTEGER NOT NULL REFERENCES study_plans(id) ON DELETE CASCADE,
    phase_id INTEGER REFERENCES study_phases(id) ON DELETE SET NULL,
    uid TEXT NOT NULL UNIQUE,
    title TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    task_date TEXT NOT NULL,
    due_date TEXT,
    task_type TEXT NOT NULL DEFAULT 'study',
    chapter_id INTEGER REFERENCES chapters(id) ON DELETE SET NULL,
    priority TEXT NOT NULL DEFAULT 'normal',
    estimated_minutes INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'pending',
    completed_at TEXT,
    sort_order INTEGER NOT NULL DEFAULT 0,
    source TEXT NOT NULL DEFAULT 'manual',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    rule_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS task_deliverables (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id INTEGER NOT NULL UNIQUE REFERENCES plan_tasks(id) ON DELETE CASCADE,
    content TEXT NOT NULL DEFAULT '',
    link TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS import_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source_path TEXT NOT NULL DEFAULT '',
    kind TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'ok',
    summary_json TEXT NOT NULL DEFAULT '{}',
    message TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS ai_conversations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL DEFAULT '新对话',
    context_type TEXT NOT NULL DEFAULT 'none',
    context_ref INTEGER,
    context_label TEXT NOT NULL DEFAULT '',
    context_snapshot TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS ai_messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    conversation_id INTEGER NOT NULL REFERENCES ai_conversations(id) ON DELETE CASCADE,
    role TEXT NOT NULL CHECK(role IN ('user', 'assistant')),
    content TEXT NOT NULL,
    reasoning TEXT NOT NULL DEFAULT '',
    sources_json TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL
);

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
);

CREATE TABLE IF NOT EXISTS exam_archives (
    session_id INTEGER PRIMARY KEY REFERENCES quiz_sessions(id) ON DELETE CASCADE,
    snapshot_json TEXT NOT NULL DEFAULT '{}',
    evaluation_md TEXT NOT NULL DEFAULT '',
    evaluation_meta_json TEXT NOT NULL DEFAULT '{}',
    evaluation_status TEXT NOT NULL DEFAULT '',
    evaluation_error TEXT NOT NULL DEFAULT '',
    evaluation_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_questions_chapter ON questions(chapter_id, active);
CREATE INDEX IF NOT EXISTS idx_questions_source ON questions(source_path, source_order);
CREATE INDEX IF NOT EXISTS idx_questions_type ON questions(question_type, active);
CREATE INDEX IF NOT EXISTS idx_attempts_question ON attempts(question_id, answered_at);
CREATE INDEX IF NOT EXISTS idx_attempts_session ON attempts(session_id);
CREATE INDEX IF NOT EXISTS idx_tasks_plan_date ON plan_tasks(plan_id, task_date);
CREATE INDEX IF NOT EXISTS idx_kp_chapter ON knowledge_points(chapter_id, archived);
CREATE INDEX IF NOT EXISTS idx_kp_document ON knowledge_points(document_id);
CREATE INDEX IF NOT EXISTS idx_docs_type ON documents(doc_type, archived);
CREATE INDEX IF NOT EXISTS idx_papers_type ON papers(paper_type);
CREATE INDEX IF NOT EXISTS idx_sessions_paper ON quiz_sessions(paper_id, started_at);
CREATE INDEX IF NOT EXISTS idx_ai_messages_conv ON ai_messages(conversation_id, id);
CREATE INDEX IF NOT EXISTS idx_ai_conversations_updated ON ai_conversations(updated_at DESC);
CREATE INDEX IF NOT EXISTS idx_ai_routes_name ON ai_routes(name);
CREATE INDEX IF NOT EXISTS idx_exam_archives_status ON exam_archives(evaluation_status);
"""


def now_ts() -> str:
    """本地时区 ISO 时间（含偏移）。"""
    return datetime.now().astimezone().isoformat(timespec="seconds")


def today_str() -> str:
    return date.today().isoformat()


def connect(db_path: Path | str | None = None) -> sqlite3.Connection:
    path = Path(db_path) if db_path else DB_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=20)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 8000")
    return conn


def init_db(db_path: Path | str | None = None) -> None:
    path = Path(db_path) if db_path else DB_PATH
    conn = connect(path)
    try:
        conn.execute("PRAGMA journal_mode = WAL")
        conn.executescript(SCHEMA_SQL)
        # 兼容早期版本：quiz_sessions 尚未带 paper_id 字段时补列。
        cols = {row["name"] for row in conn.execute("PRAGMA table_info(quiz_sessions)")}
        if "paper_id" not in cols:
            conn.execute("ALTER TABLE quiz_sessions ADD COLUMN paper_id INTEGER REFERENCES papers(id) ON DELETE SET NULL")
        wb_cols = {row["name"] for row in conn.execute("PRAGMA table_info(wrong_book)")}
        if "last_review_session_id" not in wb_cols:
            conn.execute("ALTER TABLE wrong_book ADD COLUMN last_review_session_id INTEGER")
        ai_cols = {row["name"] for row in conn.execute("PRAGMA table_info(ai_messages)")}
        if ai_cols and "sources_json" not in ai_cols:
            conn.execute("ALTER TABLE ai_messages ADD COLUMN sources_json TEXT NOT NULL DEFAULT '[]'")
        if ai_cols and "reasoning" not in ai_cols:
            conn.execute("ALTER TABLE ai_messages ADD COLUMN reasoning TEXT NOT NULL DEFAULT ''")
        route_cols = {row["name"] for row in conn.execute("PRAGMA table_info(ai_routes)")}
        if route_cols and "thinking_mode" not in route_cols:
            conn.execute("ALTER TABLE ai_routes ADD COLUMN thinking_mode TEXT NOT NULL DEFAULT 'auto'")
        # 计划自动化：阶段完成条件、阶段状态、任务自动判定规则。
        phase_cols = {row["name"] for row in conn.execute("PRAGMA table_info(study_phases)")}
        for col, ddl in (
            ("status", "TEXT NOT NULL DEFAULT 'pending'"),
            ("criteria_json", "TEXT NOT NULL DEFAULT '{}'"),
            ("completed_at", "TEXT"),
        ):
            if col not in phase_cols:
                conn.execute(f"ALTER TABLE study_phases ADD COLUMN {col} {ddl}")
        task_cols = {row["name"] for row in conn.execute("PRAGMA table_info(plan_tasks)")}
        if "rule_json" not in task_cols:
            conn.execute("ALTER TABLE plan_tasks ADD COLUMN rule_json TEXT NOT NULL DEFAULT '{}'")
        # 章节笔记由用户手动标记完成；测试与计划自动联动。
        chapter_cols = {row["name"] for row in conn.execute("PRAGMA table_info(chapters)")}
        if "notes_completed" not in chapter_cols:
            conn.execute("ALTER TABLE chapters ADD COLUMN notes_completed INTEGER NOT NULL DEFAULT 0")
        if "notes_completed_at" not in chapter_cols:
            conn.execute("ALTER TABLE chapters ADD COLUMN notes_completed_at TEXT")
        session_cols = {row["name"] for row in conn.execute("PRAGMA table_info(quiz_sessions)")}
        if "task_id" not in session_cols:
            conn.execute("ALTER TABLE quiz_sessions ADD COLUMN task_id INTEGER REFERENCES plan_tasks(id) ON DELETE SET NULL")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_sessions_task ON quiz_sessions(task_id)")
        conn.commit()
    finally:
        conn.close()


def get_setting(conn: sqlite3.Connection, key: str, default: str = "") -> str:
    row = conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    return row["value"] if row else default


def set_setting(conn: sqlite3.Connection, key: str, value: Any) -> None:
    conn.execute(
        "INSERT INTO settings(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (key, str(value)),
    )


def json_loads(value: str | None, default: Any) -> Any:
    if value is None or value == "":
        return default
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return default


def json_dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False)


def row_dict(row: sqlite3.Row | None) -> dict[str, Any] | None:
    return dict(row) if row is not None else None


def log_import(
    conn: sqlite3.Connection,
    source_path: str,
    kind: str,
    status: str,
    summary: dict[str, Any],
    message: str = "",
) -> None:
    conn.execute(
        "INSERT INTO import_logs(source_path, kind, status, summary_json, message, created_at) VALUES(?,?,?,?,?,?)",
        (source_path, kind, status, json_dumps(summary), message, now_ts()),
    )
