"""错题回炉任务自动判定（临时数据库测试）。"""
from __future__ import annotations

import shutil
import sys
import tempfile
from datetime import date, datetime, timedelta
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


def main():
    tmp_dir = Path(tempfile.mkdtemp(prefix="study-wrong-rule-"))
    tmp_db = tmp_dir / "study.db"
    try:
        shutil.copy2(DB_PATH, tmp_db)
        dbm.init_db(tmp_db)
        conn = dbm.connect(tmp_db)
        try:
            today = date.today().isoformat()
            tomorrow = (date.today() + timedelta(days=1)).isoformat()
            day_after = (date.today() + timedelta(days=2)).isoformat()
            # fixture-only 库可能没有错题：自建一条待复习错题，保留后续全部规则断言。
            if conn.execute(
                "SELECT 1 FROM wrong_book WHERE status!='mastered' LIMIT 1"
            ).fetchone() is None:
                first_q = conn.execute("SELECT id FROM questions ORDER BY id LIMIT 1").fetchone()
                ok(first_q is not None, "测试库中有可用的题目")
                now = datetime.now().astimezone().isoformat(timespec="seconds")
                conn.execute(
                    "INSERT INTO wrong_book(question_id,reason,status,added_at,updated_at,next_review_at,source) "
                    "VALUES(?,?, 'pending',?,?,?, 'manual')",
                    (int(first_q["id"]), "E2E 自建错题", now, now, f"{tomorrow}T09:00:00"),
                )
                conn.commit()
            qrow = conn.execute(
                "SELECT question_id FROM wrong_book WHERE status!='mastered' ORDER BY question_id LIMIT 1"
            ).fetchone()
            ok(qrow is not None, "测试库中存在待复习错题")
            qid = int(qrow["question_id"])
            conn.execute(
                "UPDATE wrong_book SET next_review_at=? WHERE status!='mastered'",
                (f"{tomorrow}T09:00:00",),
            )
            conn.execute(
                "UPDATE wrong_book SET next_review_at=? WHERE question_id=?",
                (f"{today}T00:00:01", qid),
            )
            conn.commit()
            ok(svc._due_wrong_count(conn, today) == 1, "只保留 1 道今日到期错题")

            plan = svc.create_plan(conn, {
                "uid": "test:wrong-rule:plan",
                "title": "错题回炉自动判定测试",
                "start_date": today, "end_date": tomorrow,
                "tasks": [{
                    "uid": "test:wrong-rule:task",
                    "title": f"错题回炉：测试（到期 1 题）",
                    "description": "完成今日到期的错题复习。",
                    "task_date": today, "due_date": today, "task_type": "review",
                    "rule": {"kind": "wrong"},
                }],
            })
            task = plan["tasks"][0]
            tid = int(task["id"])
            ok(task["rule"] == {"kind": "wrong"}, "任务规则保存为 wrong")
            ok(task["completed"] is False and task["status"] == "pending", "仍有到期错题时不勾选")
            req = task["requirements"][0]
            ok(req["code"] == "wrong" and req["met"] is False and req["due_count"] == 1,
               "条件显示还有 1 道到期错题待复习")
            ok(task["progress"]["percent"] == 0.0, "未清空时进度为 0%")
            ok(any(l["kind"] == "wrong_due" for l in task["links"]), "任务仍提供到期错题入口")

            try:
                svc.update_task(conn, tid, {"completed": True})
                raise AssertionError("未清空到期错题不应允许手动勾选自动任务")
            except svc.ApiError as exc:
                ok("自动完成" in str(exc), "未达标时拒绝手动勾选自动任务")

            svc.update_wrong_book(conn, qid, {"status": "mastered"})
            task = svc.get_task(conn, tid)
            ok(task["completed"] is True and task["status"] == "completed",
               "标记已掌握、清空到期错题后自动勾选")
            ok(task["requirements"][0]["met"] is True
               and task["requirements"][0]["detail"].endswith("剩余 0 题）"),
               "条件详情显示到期错题已清空")
            ok(task["progress"]["percent"] == 100.0, "清空后进度为 100%")
            ok(any("到期错题集 · 0 题" in l["label"] for l in task["links"]),
               "到期入口题数同步变为 0")

            svc.update_wrong_book(conn, qid, {"reset": True})
            task = svc.get_task(conn, tid)
            ok(task["completed"] is False and task["status"] == "pending",
               "重置错题后重新产生到期题，任务自动恢复未完成")
            ok(task["requirements"][0]["due_count"] == 1, "条件重新显示 1 道到期错题")

            svc.delete_wrong_book(conn, qid)
            task = svc.get_task(conn, tid)
            ok(task["completed"] is True, "移出错题本后任务自动完成")

            # 手动加入一道题并设为今日到期，验证新增入口也会触发重算
            conn.execute(
                "UPDATE wrong_book SET next_review_at=? WHERE question_id=?",
                (f"{day_after}T09:00:00", qid),
            )
            svc.add_wrong_book(conn, {"question_id": qid, "reason": "测试重新加入"})
            conn.execute(
                "UPDATE wrong_book SET next_review_at=? WHERE question_id=?",
                (f"{today}T00:00:01", qid),
            )
            conn.commit()
            task = svc.get_task(conn, tid)
            ok(task["completed"] is False, "加入错题后若到期未清空会恢复未完成")
            svc.update_wrong_book(conn, qid, {"status": "mastered"})
            ok(svc.get_task(conn, tid)["completed"] is True, "再次标记已掌握后自动完成")

            future = svc.create_plan(conn, {
                "uid": "test:wrong-rule:future-plan",
                "title": "未来错题任务测试",
                "start_date": tomorrow, "end_date": day_after,
                "tasks": [{
                    "uid": "test:wrong-rule:future-task",
                    "title": "错题回炉：未来任务（到期 1 题）",
                    "task_date": tomorrow, "due_date": tomorrow, "task_type": "review",
                    "rule": {"kind": "wrong"},
                }],
            })
            ftask = future["tasks"][0]
            ok(ftask["rule"]["kind"] == "wrong" and ftask["completed"] is False,
               "未来日期的错题回炉任务不会提前完成")

            inferred = svc.create_plan(conn, {
                "uid": "test:wrong-rule:infer-plan",
                "title": "错题回炉自动推断测试",
                "start_date": today, "end_date": today,
                "tasks": [{
                    "uid": "test:wrong-rule:infer-task",
                    "title": "错题回炉：今天已清空（到期 1 题）",
                    "task_date": today, "due_date": today, "task_type": "review",
                }],
            })["tasks"][0]
            ok(inferred["rule"]["kind"] == "wrong", "未提供 rule 的到期错题回炉任务自动推断为 wrong")
            ok(inferred["completed"] is True, "无到期错题时新建推断任务立即自动完成")
            ok(svc.get_task(conn, int(inferred["id"]))["completed"] is True,
               "后续读取仍保持自动完成状态")
        finally:
            conn.close()
        print("WRONG_RULE_TEST=PASS")
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


if __name__ == "__main__":
    main()
