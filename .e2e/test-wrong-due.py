"""错题本“今日到期”口径与错题回炉快速链接测试（临时数据库）。"""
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
    tmp_dir = Path(tempfile.mkdtemp(prefix="study-wrong-due-"))
    tmp_db = tmp_dir / "study.db"
    shutil.copy2(DB_PATH, tmp_db)
    dbm.init_db(tmp_db)
    conn = dbm.connect(tmp_db)
    try:
        today = svc._today()
        tomorrow = (date.fromisoformat(today) + timedelta(days=1)).isoformat()
        # fixture-only 库可能没有预置错题：自建/调整一条今日到期错题，后续断言保持原口径验证。
        pending_row = conn.execute(
            "SELECT question_id FROM wrong_book WHERE status!='mastered' ORDER BY question_id LIMIT 1"
        ).fetchone()
        if pending_row is None:
            first_q = conn.execute("SELECT id FROM questions ORDER BY id LIMIT 1").fetchone()
            ok(first_q is not None, "测试库中有可用的题目")
            now = datetime.now().astimezone().isoformat(timespec="seconds")
            conn.execute(
                "INSERT INTO wrong_book(question_id,reason,status,added_at,updated_at,next_review_at,source) "
                "VALUES(?,?, 'pending',?,?,?, 'manual')",
                (int(first_q["id"]), "E2E 自建到期错题", now, now, f"{today}T01:00:00+08:00"),
            )
            pending_row = {"question_id": first_q["id"]}
        conn.execute(
            "UPDATE wrong_book SET next_review_at=? WHERE question_id=? AND status!='mastered'",
            (f"{today}T01:00:00+08:00", int(pending_row["question_id"])),
        )
        conn.commit()
        base = svc.list_wrong_book(conn, {})
        ok("due_date" in base and base["due_date"] == today, "错题本按本地自然日计算到期")
        ok(base["due"] == svc._due_wrong_count(conn, today), "错题本统计的到期数与统一口径一致")
        ok(base["due"] > 0, "今日（12-28）存在到期错题，而不是按当前时刻算成 0")

        due = svc.get_due_wrong_set(conn, {"date": today})
        pending = [it for it in base["items"] if it["status"] != "mastered"]
        expected = [it for it in pending if not it.get("next_review_at") or str(it["next_review_at"])[:10] <= today]
        ok(due["count"] == len(expected) == due["total"], "今日到期错题集包含所有待复习的自然日到期题")
        ok(all(it["due"] for it in due["items"]), "到期错题集返回的题目全部标记 due")
        ok({int(it["question"]["id"]) for it in due["items"]} == {int(it["question"]["id"]) for it in expected}, "到期集合与日期口径逐题一致")
        tomorrow_set = svc.get_due_wrong_set(conn, {"date": tomorrow})
        ok(tomorrow_set["count"] >= due["count"], "指定明天日期时包含明天新增的到期题")
        ok({int(it["question"]["id"]) for it in due["items"]} <= {int(it["question"]["id"]) for it in tomorrow_set["items"]}, "今日到期集合是明日到期集合的子集")

        # 同一天内尚未到具体时刻的题也应算今日到期；明日的题不能提前进入今日集合。
        row = conn.execute(
            "SELECT question_id FROM wrong_book WHERE status!='mastered' AND question_id NOT IN "
            "(SELECT question_id FROM wrong_book WHERE status!='mastered' AND substr(COALESCE(next_review_at,''),1,10)>?) LIMIT 1",
            (today,),
        ).fetchone()
        if row:
            qid = int(row["question_id"])
            conn.execute("UPDATE wrong_book SET next_review_at=? WHERE question_id=?", (f"{today}T23:59:59+08:00", qid))
            conn.commit()
            same_day = svc.get_due_wrong_set(conn, {"date": today})
            ok(any(int(it["question"]["id"]) == qid for it in same_day["items"]), "同一天 23:59 的题在当天凌晨也算今日到期")
            conn.execute("UPDATE wrong_book SET next_review_at=? WHERE question_id=?", (f"{tomorrow}T00:00:01+08:00", qid))
            conn.commit()
            tomorrow_set = svc.get_due_wrong_set(conn, {"date": today})
            ok(all(int(it["question"]["id"]) != qid for it in tomorrow_set["items"]), "次日 00:00 的题不会提前进入今日到期集合")
            conn.execute("UPDATE wrong_book SET next_review_at=? WHERE question_id=?", (f"{today}T01:00:00+08:00", qid))
            conn.commit()
            base = svc.list_wrong_book(conn, {})
            due = svc.get_due_wrong_set(conn, {"date": today})

        session = svc.create_session(conn, {"mode": "review", "due_date": today, "title": "今日到期错题复习"})
        ok(session["total_questions"] == due["count"], "开始今日到期复习创建的题量等于到期集合数量")
        ok({int(q["id"]) for q in session["questions"]} == {int(it["question"]["id"]) for it in due["items"]}, "复习会话题目与今日到期错题集一致")
        conn.execute("DELETE FROM quiz_sessions WHERE id=?", (session["id"],))
        conn.commit()

        all_pending = svc.create_session(conn, {"mode": "wrong"})
        ok(all_pending["total_questions"] == base["pending"], "全部错题练习仍包含所有待复习题")
        conn.execute("DELETE FROM quiz_sessions WHERE id=?", (all_pending["id"],))
        conn.commit()

        # fixture 基线当天不一定恰好有错题回炉任务；在隔离临时库中自建一个今日 review 任务，
        # 验证仪表盘会为它生成今日到期错题快速链接（不依赖历史生产数据）。
        plans = svc.list_plans(conn, {})
        base_plan = next(p for p in plans["items"] if p["title"].startswith("软件设计师"))
        svc.add_task(conn, int(base_plan["id"]), {
            "phase_id": int(base_plan["phases"][0]["id"]),
            "title": "今日错题回炉（E2E 自建）",
            "task_type": "review",
            "task_date": today,
            "due_date": today,
            "rule": {"kind": "wrong"},
        })
        dash = svc.get_dashboard(conn)
        ok(dash["due_wrong_count"] == due["count"], "首页今日到期错题数与错题本一致")
        linked = [t for t in dash["today_tasks"] if any(l.get("kind") == "wrong_due" for l in (t.get("links") or []))]
        ok(bool(linked), "今日错题回炉任务返回快速链接")
        link = next(l for t in linked for l in t["links"] if l.get("kind") == "wrong_due")
        ok(link["href"] == "#/wrong?tab=due", "快速链接指向错题本今日到期列表")
        ok(f"· {due['count']} 题" in link["label"], "快速链接显示当前到期题量")

        stats = svc.get_wrong_book_stats(conn, {"date": today})
        ok(stats["due"] == due["count"] and stats["due_date"] == today, "错题统计接口同样支持自然日口径")
        print("WRONG_DUE_TEST=PASS")
    finally:
        conn.close()
        shutil.rmtree(tmp_dir, ignore_errors=True)


if __name__ == "__main__":
    main()
