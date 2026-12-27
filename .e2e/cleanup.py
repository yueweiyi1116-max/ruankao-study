"""移除端到端测试产生的 E2E 临时数据，不改动正式题库/笔记/计划。"""
import sqlite3
import sys
from pathlib import Path

DB = Path(__file__).resolve().parent.parent / "data" / "study.db"
con = sqlite3.connect(DB)
con.execute("PRAGMA foreign_keys = OFF")

qids = [r[0] for r in con.execute("SELECT id FROM questions WHERE stem LIKE 'E2E%' OR source_name = 'E2E测试'")]
sids = set()
for qid in qids:
    sids.update(r[0] for r in con.execute("SELECT session_id FROM session_questions WHERE question_id=?", (qid,)))
    sids.update(r[0] for r in con.execute("SELECT session_id FROM attempts WHERE question_id=?", (qid,)))
sids.update(r[0] for r in con.execute("SELECT id FROM quiz_sessions WHERE title LIKE 'E2E%'"))

if qids:
    marks = ",".join("?" * len(qids))
    con.execute(f"DELETE FROM attempts WHERE question_id IN ({marks})", qids)
    con.execute(f"DELETE FROM wrong_book WHERE question_id IN ({marks})", qids)
    con.execute(f"DELETE FROM session_questions WHERE question_id IN ({marks})", qids)
if sids:
    marks = ",".join("?" * len(sids))
    con.execute(f"DELETE FROM attempts WHERE session_id IN ({marks})", tuple(sids))
    con.execute(f"DELETE FROM session_questions WHERE session_id IN ({marks})", tuple(sids))
    con.execute(f"DELETE FROM quiz_sessions WHERE id IN ({marks})", tuple(sids))
if qids:
    marks = ",".join("?" * len(qids))
    con.execute(f"DELETE FROM questions WHERE id IN ({marks})", qids)

con.execute("DELETE FROM knowledge_points WHERE title LIKE 'E2E%'")

plan_ids = [r[0] for r in con.execute("SELECT id FROM study_plans WHERE title LIKE 'E2E%'")]
if plan_ids:
    marks = ",".join("?" * len(plan_ids))
    con.execute(f"DELETE FROM plan_tasks WHERE plan_id IN ({marks})", plan_ids)
    con.execute(f"DELETE FROM study_phases WHERE plan_id IN ({marks})", plan_ids)
    con.execute(f"DELETE FROM study_plans WHERE id IN ({marks})", plan_ids)

con.commit()
print(f"cleanup: questions={len(qids)} sessions={len(sids)} plans={len(plan_ids)}")
for table in ("questions", "knowledge_points", "documents", "papers", "study_plans", "plan_tasks", "wrong_book", "attempts"):
    print(table, con.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
con.close()
