"""计划任务自动判定、阶段门禁与任务详情数据链路测试（临时数据库）。"""
from __future__ import annotations

import json
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.stdout.reconfigure(encoding="utf-8")

from backend import db as dbm  # noqa: E402
from backend import services as svc  # noqa: E402


def ok(cond: bool, msg: str):
    if not cond:
        raise AssertionError(msg)
    print(f"  PASS  {msg}")


def main():
    tmp_dir = Path(tempfile.mkdtemp(prefix="study-plan-"))
    tmp_db = tmp_dir / "study.db"
    shutil.copy2(ROOT / "data" / "study.db", tmp_db)
    dbm.init_db(tmp_db)
    conn = dbm.connect(tmp_db)
    try:
        # 生产基线可迁移，并给原本 65 个任务补齐规则
        plans = svc.list_plans(conn, {})
        base_plan = next(p for p in plans["items"] if p["title"].startswith("软件设计师"))
        ok(base_plan["task_count"] == 65, "原有计划仍是 65 个任务")
        ok(all(t.get("rule") and t.get("requirements") for t in base_plan["tasks"]), "每个任务都补齐了规则与完成条件")
        raw_kinds = {
            json.loads(row["rule_json"]).get("kind")
            for row in conn.execute("SELECT rule_json FROM plan_tasks WHERE plan_id=?", (base_plan["id"],))
            if row["rule_json"]
        }
        ok({"knowledge", "test", "deliverable"} <= raw_kinds, "原始规则覆盖知识学习、测试与交付物")
        effective_kinds = {t["rule"]["kind"] for t in base_plan["tasks"]}
        ok(effective_kinds == {"test", "deliverable"}, "缺少知识点的任务生效规则自动降级为交付物")
        fallbacks = [t for t in base_plan["tasks"] if t["rule"].get("fallback_of") == "knowledge"]
        ok(len(fallbacks) > 0, "降级任务保留原知识规则的说明")
        ok(all(t["rule_status"] != "blocked" for t in base_plan["tasks"]), "现有任务因缺资料不再阻塞")
        adapted = [
            t for t in base_plan["tasks"]
            if "按可用题量调整" in " ".join(r.get("text", "") for r in t["requirements"])
        ]
        ok(len(adapted) > 0, "题库不足的任务按可用题量自动适配")
        phases = base_plan["phases"]
        ok(len(phases) == 4 and all("criteria" in p and "requirement_summary" in p for p in phases), "四个阶段带门禁条件与摘要")
        ok(phases[0]["status"] == "active" and phases[1]["status"] == "pending", "阶段按日期门禁为 active/pending")

        today = svc._today()
        plan = svc.create_plan(conn, {
            "title": "临时自测计划",
            "description": "自动化测试",
            "start_date": today,
            "end_date": "2099-12-31",
            "phases": [{"name": "阶段一", "start_date": today, "end_date": "2099-12-31",
                        "goal": "三项条件全部达标", "criteria": {"min_task_pct": 100, "min_avg_score": 60, "require_deliverables": True}}],
        })
        pid = int(plan["id"])
        phase = plan["phases"][0]
        phase_id = int(phase["id"])

        # 1. 知识任务：掌握率达标自动勾选、撤回掌握会重新变为未完成
        plan = svc.add_task(conn, pid, {
            "phase_id": phase_id, "title": "自测-知识掌握", "task_type": "study", "chapter_id": 4,
            "task_date": today, "due_date": today, "rule": {"kind": "knowledge", "chapter_id": 4, "target_mastery_pct": 5},
        })
        k_task = next(t for t in plan["tasks"] if t["title"] == "自测-知识掌握")
        ktid = int(k_task["id"])
        ok(not k_task["completed"] and k_task["rule_status"] == "pending", "知识任务初始未完成")
        kps = conn.execute("SELECT id FROM knowledge_points WHERE chapter_id=4 AND archived=0 ORDER BY id LIMIT 2").fetchall()
        ok(len(kps) == 2, "章节 4 至少有两个知识点")
        svc.update_knowledge(conn, int(kps[0]["id"]), {"mastery_status": "mastered"})
        ok(not svc.get_task(conn, ktid)["completed"], "掌握 1 个知识点未达 5% 目标")
        svc.update_knowledge(conn, int(kps[1]["id"]), {"mastery_status": "mastered"})
        k_done = svc.get_task(conn, ktid)
        ok(k_done["completed"] and k_done["rule_status"] == "met", "掌握率达标后任务自动勾选")
        ok("knowledge" in {r["code"] for r in k_done["requirements"] if r["met"]}, "完成条件标记知识学习已达成")
        svc.update_knowledge(conn, int(kps[0]["id"]), {"mastery_status": "learning"})
        ok(not svc.get_task(conn, ktid)["completed"], "掌握率下降后任务自动取消勾选")
        svc.update_knowledge(conn, int(kps[0]["id"]), {"mastery_status": "mastered"})
        ok(svc.get_task(conn, ktid)["completed"], "再次达标后自动恢复完成")

        # 2. 测试任务：通过任务入口做题并交卷，达标自动勾选
        plan = svc.add_task(conn, pid, {
            "phase_id": phase_id, "title": "自测-章节测试", "task_type": "practice", "chapter_id": 1,
            "description": "完成章节 1 的 5 题练习并达到 60%",
            "task_date": today, "due_date": today,
            "rule": {"kind": "test", "chapter_ids": [1], "min_questions": 5, "min_score_pct": 60,
                     "session_mode": "practice", "deliverable_required": False},
        })
        t_task = next(t for t in plan["tasks"] if t["title"] == "自测-章节测试")
        ttid = int(t_task["id"])
        ok(t_task["rule_status"] == "pending" and t_task["test_info"]["can_start"], "测试任务可开始")
        ok("test" in {l["kind"] for l in t_task["links"]} and "knowledge" in {l["kind"] for l in svc.get_task(conn, ktid)["links"]}, "任务返回可直接打开的学习/测试链接")
        session = svc.start_task_test(conn, ttid)
        sid = int(session["id"])
        ok(session.get("task_id") == ttid and len(session["questions"]) == 5, "任务入口创建 5 题练习并关联 task_id")
        for q in session["questions"]:
            detail = svc.get_question(conn, int(q["id"]))
            svc.save_answer(conn, sid, {"question_id": int(q["id"]), "answer": detail["answer"]})
        submitted = svc.submit_session(conn, sid)
        ok(submitted["status"] == "completed" and float(submitted["earned_score"]) == float(submitted["total_score"]), "交卷后满分")
        t_done = svc.get_task(conn, ttid)
        ok(t_done["completed"] and t_done["test_info"]["best"]["score_pct"] == 100.0, "测试达标后任务自动勾选并记录最佳成绩")

        # 3. 交付物任务：保存后勾选；三项任务都完成且阶段门禁通过后阶段自动完成
        plan = svc.add_task(conn, pid, {
            "phase_id": phase_id, "title": "自测-学习交付物", "task_type": "deliverable",
            "task_date": today, "due_date": today, "rule": {"kind": "deliverable", "deliverable_required": True},
        })
        d_task = next(t for t in plan["tasks"] if t["title"] == "自测-学习交付物")
        dtid = int(d_task["id"])
        phase_before = next(p for p in svc.get_plan(conn, pid)["phases"] if p["id"] == phase_id)
        ok(phase_before["status"] == "active" and not phase_before["gate_met"], "任务未全部达标时阶段未完成")
        d_done = svc.save_task_deliverable(conn, dtid, {"content": "整理完成：知识点与错题复盘", "link": ""})
        ok(d_done["completed"] and d_done["deliverable"]["content"], "提交交付物后任务自动勾选")
        phase_done = next(p for p in svc.get_plan(conn, pid)["phases"] if p["id"] == phase_id)
        ok(phase_done["gate_met"] and phase_done["status"] == "completed" and phase_done["completed_at"], "阶段门禁通过后自动完成")
        ok(phase_done["completed_count"] == 3 and phase_done["test_avg"] == 100.0, "阶段摘要统计任务、均分正确")

        # 4. 自动任务不能手动勾选未达标状态
        plan = svc.add_task(conn, pid, {
            "phase_id": phase_id, "title": "自测-未完成自动任务", "task_type": "deliverable",
            "task_date": today, "due_date": today, "rule": {"kind": "deliverable", "deliverable_required": True},
        })
        lock_task = next(t for t in plan["tasks"] if t["title"] == "自测-未完成自动任务")
        blocked = False
        try:
            svc.update_task(conn, int(lock_task["id"]), {"completed": True})
        except svc.ApiError as exc:
            blocked = "自动完成" in str(exc)
        ok(blocked, "自动任务未达标时拒绝手动勾选")
        svc.delete_task(conn, int(lock_task["id"]))

        # 5. 今日任务与计划总览返回展示所需字段
        dash = svc.get_dashboard(conn)
        today_titles = {t["title"] for t in dash["today_tasks"]}
        ok("自测-章节测试" in today_titles, "今日任务包含可核验任务")
        shown = next(t for t in dash["today_tasks"] if t["title"] == "自测-章节测试")
        ok(shown["description"] and shown["rule_label"] and shown["requirements"] and shown["links"] and shown["progress"]["percent"] > 0, "任务概述、规则、进度与链接字段齐全")
        ok(svc.get_stats(conn)["active_plan_tasks_done"] >= 3, "总览完成数随自动判定更新")

        data = svc.export_json(conn)
        ok("task_deliverables" in data["tables"], "导出包含任务交付物表")
        print("PLAN_AUTOMATION_TEST=PASS")
    finally:
        conn.close()
        shutil.rmtree(tmp_dir, ignore_errors=True)


if __name__ == "__main__":
    main()
