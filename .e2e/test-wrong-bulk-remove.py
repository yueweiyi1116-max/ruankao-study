"""将本次答对且仍在错题本的题目批量移出错题本（临时数据库测试）。"""
from __future__ import annotations

import json
import shutil
import sys
import tempfile
from pathlib import Path

from e2e_config import DB_PATH, ROOT

sys.path.insert(0, str(ROOT))
sys.stdout.reconfigure(encoding="utf-8")

from backend import db as dbm  # noqa: E402
from backend import services as svc  # noqa: E402


def ok(cond: bool, msg: str):
    if not cond:
        raise AssertionError(msg)
    print(f"  PASS  {msg}")


def correct_answer(row) -> list[str]:
    data = json.loads(row["answer_json"] or "{}")
    ans = data.get("answers", [])
    if not isinstance(ans, list):
        ans = [ans]
    return [str(x) for x in ans]


def main():
    tmp_dir = Path(tempfile.mkdtemp(prefix="study-wrong-bulk-"))
    tmp_db = tmp_dir / "study.db"
    shutil.copy2(DB_PATH, tmp_db)
    dbm.init_db(tmp_db)
    conn = dbm.connect(tmp_db)
    try:
        qrows = conn.execute(
            "SELECT q.id, q.question_type, q.answer_json FROM wrong_book w "
            "JOIN questions q ON q.id=w.question_id "
            "WHERE w.status!='mastered' AND q.active=1 AND q.question_type IN ('single','multiple','judge') "
            "AND COALESCE(q.answer_json,'')!='' ORDER BY q.id LIMIT 3"
        ).fetchall()
        clean = conn.execute(
            "SELECT q.id, q.question_type, q.answer_json FROM questions q "
            "WHERE q.active=1 AND q.question_type IN ('single','multiple','judge') "
            "AND COALESCE(q.answer_json,'')!='' AND q.id NOT IN (SELECT question_id FROM wrong_book) "
            "ORDER BY q.id LIMIT 1"
        ).fetchone()

        # fixture-only 库可能题目/错题不足：自建客观题与待复习错题，保持后续完整断言。
        def seed_objective(stem: str):
            created = svc.create_question(conn, {
                "stem": stem,
                "question_type": "single",
                "options": [{"key": "A", "text": "正确"}, {"key": "B", "text": "错误"}],
                "answer": ["A"],
                "explanation": "E2E 自建客观题",
            })
            return conn.execute(
                "SELECT q.id, q.question_type, q.answer_json FROM questions q WHERE q.id=?",
                (int(created["id"]),),
            ).fetchone()

        seed_index = 0
        while len(qrows) < 3:
            seed_index += 1
            row = seed_objective(f"E2E 错题批量移出：自建错题 {seed_index}")
            svc.add_wrong_book(conn, {"question_id": int(row["id"]), "reason": "E2E 自建错题"})
            qrows = conn.execute(
                "SELECT q.id, q.question_type, q.answer_json FROM wrong_book w "
                "JOIN questions q ON q.id=w.question_id "
                "WHERE w.status!='mastered' AND q.active=1 AND q.question_type IN ('single','multiple','judge') "
                "AND COALESCE(q.answer_json,'')!='' ORDER BY q.id LIMIT 3"
            ).fetchall()
        ok(len(qrows) == 3, "测试库中有至少 3 道待复习客观错题")
        if clean is None:
            clean = seed_objective("E2E 错题批量移出：自建普通题")
        ok(clean is not None, "测试库中有 1 道不在错题本里的客观题")
        qids = [int(r["id"]) for r in qrows] + [int(clean["id"])]
        session = svc.create_session(conn, {"mode": "practice", "question_ids": qids, "title": "批量移出错题本测试"})
        sid = int(session["id"])
        ok(int(session["total_questions"]) == 4, "创建临时答题会话（3 道错题 + 1 道普通题）")

        for row in qrows[:2]:
            svc.save_answer(conn, sid, {"question_id": int(row["id"]), "answer": correct_answer(row)})
        svc.save_answer(conn, sid, {"question_id": int(qrows[2]["id"]), "answer": ["__wrong__"]})
        svc.save_answer(conn, sid, {"question_id": int(clean["id"]), "answer": correct_answer(clean)})
        detail = svc.submit_session(conn, sid)
        ok(detail["status"] == "completed", "交卷后会话为已完成")
        by_id = {int(q["id"]): q for q in detail["questions"]}
        ok(by_id[int(qrows[0]["id"])]["attempt"]["is_correct"] is True, "第 1 道错题答对")
        ok(by_id[int(qrows[1]["id"])]["attempt"]["is_correct"] is True, "第 2 道错题答对")
        ok(by_id[int(qrows[2]["id"])]["attempt"]["is_correct"] is False, "第 3 道错题答错")
        ok(by_id[int(clean["id"])]["attempt"]["is_correct"] is True, "普通题答对")
        ok(all(by_id[int(r["id"])]["in_wrong_book"] is True for r in qrows), "交卷详情标出三题仍在错题本")

        wrong_before = svc.list_wrong_book(conn, {})
        total_before = int(wrong_before["total"])
        attempts_before = conn.execute("SELECT COUNT(*) AS c FROM attempts WHERE session_id=?", (sid,)).fetchone()["c"]
        res = svc.remove_correct_wrong_book(conn, {"session_id": sid})
        removed_ids = {int(x) for x in res["removed_question_ids"]}
        ok(res["ok"] is True and int(res["removed"]) == 2, "批量移出只处理本次答对且在错题本中的 2 题")
        ok(removed_ids == {int(qrows[0]["id"]), int(qrows[1]["id"])}, "返回的已移出题号与原错题一致")
        ok(all(conn.execute("SELECT 1 FROM wrong_book WHERE question_id=?", (qid,)).fetchone() is None for qid in removed_ids), "两道答对错题已从错题本删除")
        ok(conn.execute("SELECT 1 FROM wrong_book WHERE question_id=?", (int(qrows[2]["id"]),)).fetchone() is not None, "答错的错题仍留在错题本")
        ok(conn.execute("SELECT 1 FROM wrong_book WHERE question_id=?", (int(clean["id"]),)).fetchone() is None, "不在错题本里的答对题不会被误操作")
        wrong_after = svc.list_wrong_book(conn, {})
        ok(int(wrong_after["total"]) == total_before - 2, "错题本总数准确减少 2")
        attempts_after = conn.execute("SELECT COUNT(*) AS c FROM attempts WHERE session_id=?", (sid,)).fetchone()["c"]
        ok(int(attempts_after) == int(attempts_before) == 4, "移出错题本不会删除答题记录")

        again = svc.remove_correct_wrong_book(conn, {"session_id": sid})
        ok(int(again["removed"]) == 0 and again["removed_question_ids"] == [], "重复调用是幂等的，不会重复计数")
        try:
            svc.remove_correct_wrong_book(conn, {"session_id": 99999999})
            raise AssertionError("不存在的会话应报错")
        except svc.ApiError as err:
            ok(err.status == 404, "不存在的 session_id 返回 404")
        try:
            svc.remove_correct_wrong_book(conn, {})
            raise AssertionError("缺少 session_id 应报错")
        except svc.ApiError as err:
            ok(err.status == 400, "缺少 session_id 返回 400")
        print("BULK_REMOVE_TEST=PASS")
    finally:
        conn.close()
        shutil.rmtree(tmp_dir, ignore_errors=True)


if __name__ == "__main__":
    main()
