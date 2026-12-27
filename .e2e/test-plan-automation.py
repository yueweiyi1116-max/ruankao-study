"""计划自动判定测试：章节笔记勾选、测试达标、组合任务与阶段门禁（临时数据库）。"""
from __future__ import annotations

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


def answer_all(conn, sid: int):
    for q in svc.get_session(conn, sid)["questions"]:
        detail = svc.get_question(conn, int(q["id"]))
        svc.save_answer(conn, sid, {"question_id": int(q["id"]), "answer": detail["answer"]})
    return svc.submit_session(conn, sid)


def main():
    tmp_dir = Path(tempfile.mkdtemp(prefix="study-plan-"))
    tmp_db = tmp_dir / "study.db"
    shutil.copy2(DB_PATH, tmp_db)
    dbm.init_db(tmp_db)
    conn = dbm.connect(tmp_db)
    try:
        # 隔离真实用户当天已完成的记录，避免临时测试任务被现有今天的测试成绩直接判为达标
        today = svc._today()
        conn.execute(
            "UPDATE quiz_sessions SET completed_at = '1999-01-01' || substr(completed_at, 11) "
            "WHERE substr(completed_at, 1, 10) = ?",
            (today,),
        )
        # 章节笔记勾选状态也属于真实用户数据，临时测试库统一从“未完成”开始
        conn.execute("UPDATE chapters SET notes_completed = 0")
        conn.commit()
        # 1. 生产基线可迁移，12-27 重启版至少 115 个任务都已带完成规则（后续每日任务可继续追加）
        plans = svc.list_plans(conn, {})
        base_plan = next(p for p in plans["items"] if p["title"].startswith("软件设计师"))
        ok(base_plan["task_count"] >= 115, "重启基线计划不少于 115 个任务（含每日追加任务）")
        ok(all(t.get("rule") and t.get("requirements") for t in base_plan["tasks"]), "每个任务都补齐了规则与完成条件")
        effective_kinds = {t["rule"]["kind"] for t in base_plan["tasks"]}
        ok(effective_kinds <= {"notes", "test", "combo", "wrong", "manual"}, "原有任务只使用新规则类型")
        ok({"test", "combo"} <= effective_kinds, "自动规则覆盖测试与笔记+测试组合任务")
        ok(len([t for t in base_plan["tasks"] if t["rule"]["kind"] == "combo" and any(r.get("code") == "notes" for r in t["requirements"])]) >= 2, "组合任务包含章节笔记条件")
        # fixture-only 题库只覆盖部分章节（20 题），不能假设所有基线任务都有足够资料。
        # 有效不变量：只有测试类条件会因题量/套卷不足而 blocked，且必须附带可读原因；
        # 其余基线任务仍为 pending（未被误判阻塞）。
        blocked_tasks = [t for t in base_plan["tasks"] if t["rule_status"] == "blocked"]
        blocked_reqs = [
            (t, r) for t in base_plan["tasks"] for r in (t.get("requirements") or []) if r.get("blocked")
        ]
        ok(bool(blocked_tasks) == bool(blocked_reqs)
           and all(t["rule_status"] == "blocked" for t, _ in blocked_reqs),
           "基线任务的阻塞状态与阻塞条件一致")
        ok(all(r.get("code") == "test" and r.get("detail") for _, r in blocked_reqs),
           "基线任务仅因测试题量/套卷资料不足而阻塞，并给出可读原因")
        ok(all(t["rule_status"] == "pending" for t in base_plan["tasks"] if t["id"] not in {x["id"] for x in blocked_tasks}),
           "资料充足的基线任务保持 pending，不被误判阻塞")
        adapted = [
            t for t in base_plan["tasks"]
            if "按可用题量调整" in " ".join(r.get("text", "") for r in t["requirements"])
        ]
        ok(len(adapted) > 0, "题量不足的测试任务按可用题量自动适配")
        phases = base_plan["phases"]
        ok(len(phases) == 4 and all("criteria" in p and "requirement_summary" in p for p in phases), "四个阶段带门禁条件与摘要")
        ok(phases[0]["status"] == "active" and phases[1]["status"] == "pending", "阶段按日期门禁为 active/pending")

        plan = svc.create_plan(conn, {
            "title": "临时自动判定计划",
            "description": "自动化测试",
            "start_date": today,
            "end_date": "2099-12-31",
            "phases": [{"name": "阶段一", "start_date": today, "end_date": "2099-12-31",
                        "goal": "自动判定与阶段门禁", "criteria": {"min_task_pct": 100, "min_avg_score": 60}}],
        })
        pid = int(plan["id"])
        phase_id = int(plan["phases"][0]["id"])
        # 先放一个待完成的手动任务，避免阶段在后续断言前就自动完成
        plan = svc.add_task(conn, pid, {
            "phase_id": phase_id, "title": "自测-手动确认", "task_type": "review",
            "task_date": today, "due_date": today, "rule": {"kind": "manual"},
        })
        mtid = int(next(t for t in plan["tasks"] if t["title"] == "自测-手动确认")["id"])

        # 2. 笔记任务：自主勾选章节笔记后自动完成；备注不影响判定
        plan = svc.add_task(conn, pid, {
            "phase_id": phase_id, "title": "自测-章节笔记", "task_type": "study", "chapter_id": 4,
            "task_date": today, "due_date": today,
            "rule": {"kind": "notes", "chapter_ids": [4]},
        })
        n_task = next(t for t in plan["tasks"] if t["title"] == "自测-章节笔记")
        ntid = int(n_task["id"])
        ok(not n_task["completed"] and n_task["rule_status"] == "pending", "笔记任务初始未完成")
        note_req = next(r for r in n_task["requirements"] if r["code"] == "notes")
        ok(
            note_req["items"] and "task=" in note_req["items"][0]["href"] and "open=first" in note_req["items"][0]["href"],
            "笔记要求返回可点击的任务分组链接",
        )
        ok(
            note_req.get("group_href") and all(it["href"] == note_req["group_href"] for it in note_req["items"]),
            "笔记章节归入同一任务分组链接",
        )
        note_links = [l for l in n_task["links"] if l["kind"] == "notes"]
        ok(len(note_links) == 1 and note_links[0]["href"] == note_req["group_href"], "任务只返回一个学习笔记分组链接")
        svc.save_task_deliverable(conn, ntid, {"content": "学习备注：二分查找边界要写清楚", "link": ""})
        n_after_note = svc.get_task(conn, ntid)
        ok(not n_after_note["completed"] and n_after_note["note"].startswith("学习备注"), "保存备注不会自动完成任务")
        svc.set_chapter_notes(conn, 4, {"completed": True})
        n_done = svc.get_task(conn, ntid)
        ok(n_done["completed"] and n_done["rule_status"] == "met", "章节笔记达标后任务自动勾选")
        svc.set_chapter_notes(conn, 4, {"completed": False})
        ok(not svc.get_task(conn, ntid)["completed"], "取消笔记完成后任务自动取消勾选")
        svc.set_chapter_notes(conn, 4, {"completed": True})
        ok(svc.get_task(conn, ntid)["completed"], "笔记重新勾选后任务恢复完成")

        # 3. 测试任务：通过任务入口生成测试，交卷达标后自动勾选
        plan = svc.add_task(conn, pid, {
            "phase_id": phase_id, "title": "自测-章节测试", "task_type": "practice", "chapter_id": 1,
            "description": "完成章节 1 的 5 题练习并达到 60%",
            "task_date": today, "due_date": today,
            "rule": {"kind": "test", "chapter_ids": [1], "min_questions": 5, "min_score_pct": 60,
                     "session_mode": "practice"},
        })
        t_task = next(t for t in plan["tasks"] if t["title"] == "自测-章节测试")
        ttid = int(t_task["id"])
        ok(t_task["rule_status"] == "pending" and t_task["test_info"]["can_start"], "测试任务可开始")
        ok("test" in {l["kind"] for l in t_task["links"]}, "任务返回可直接进入的测试链接")
        session = svc.start_task_test(conn, ttid)
        sid = int(session["id"])
        ok(session.get("task_id") == ttid and len(session["questions"]) == 5, "任务入口创建 5 题练习并关联 task_id")
        submitted = answer_all(conn, sid)
        ok(submitted["status"] == "completed" and float(submitted["earned_score"]) == float(submitted["total_score"]), "交卷后满分")
        t_done = svc.get_task(conn, ttid)
        ok(t_done["completed"] and t_done["test_info"]["best"]["score_pct"] == 100.0, "测试达标后任务自动勾选并记录最佳成绩")

        # 今日任务与总览：计划仍在进行中时就能看到可核验任务概述、规则、进度与链接
        dash = svc.get_dashboard(conn)
        today_titles = [t["title"] for t in dash["today_tasks"]]
        ok("自测-章节测试" in today_titles, "今日任务包含可核验任务")
        shown = next(t for t in dash["today_tasks"] if t["title"] == "自测-章节测试")
        ok(shown["description"] and shown["rule_label"] and shown["requirements"] and shown["links"] and shown["progress"]["percent"] > 0, "任务概述、规则、进度与链接字段齐全")
        ok(svc.get_stats(conn)["active_plan_tasks_done"] >= 2, "总览完成数随自动判定更新")

        # 4. 组合任务：笔记 + 测试两项都达标才完成
        plan = svc.add_task(conn, pid, {
            "phase_id": phase_id, "title": "自测-笔记与测试组合", "task_type": "study", "chapter_id": 4,
            "description": "复习第 4 章并完成 5 题", "task_date": today, "due_date": today,
            "rule": {"kind": "combo", "chapter_ids": [4], "min_questions": 5, "min_score_pct": 60,
                     "session_mode": "practice"},
        })
        c_task = next(t for t in plan["tasks"] if t["title"] == "自测-笔记与测试组合")
        ctid = int(c_task["id"])
        ok(not c_task["completed"] and {r["code"] for r in c_task["requirements"]} == {"notes", "test"}, "组合任务同时包含笔记与测试条件")
        # 笔记已达标，但测试尚未完成
        ok(not svc.get_task(conn, ctid)["completed"], "笔记已达标而测试未完成时组合任务不完成")
        c_session = svc.start_task_test(conn, ctid)
        c_submitted = answer_all(conn, int(c_session["id"]))
        ok(c_submitted["status"] == "completed", "组合任务的测试可以完成")
        ok(svc.get_task(conn, ctid)["completed"], "组合任务笔记与测试都达标后自动勾选")
        svc.set_chapter_notes(conn, 4, {"completed": False})
        ok(not svc.get_task(conn, ctid)["completed"], "取消笔记后组合任务自动取消勾选")
        svc.set_chapter_notes(conn, 4, {"completed": True})
        ok(svc.get_task(conn, ctid)["completed"], "笔记恢复后组合任务自动恢复完成")

        # 5. 手动任务：仍可手动确认，备注不参与判定
        svc.save_task_deliverable(conn, mtid, {"content": "手动任务备注", "link": ""})
        ok(not svc.get_task(conn, mtid)["completed"], "手动任务保存备注后仍需手动确认")
        svc.update_task(conn, mtid, {"completed": True})
        ok(svc.get_task(conn, mtid)["completed"], "手动任务可以勾选完成")

        # 6. 自动任务拒绝手动勾选
        plan = svc.add_task(conn, pid, {
            "phase_id": phase_id, "title": "自测-未完成自动任务", "task_type": "deliverable",
            "task_date": today, "due_date": today, "rule": {"kind": "notes", "chapter_ids": [1]},
        })
        lock_task = next(t for t in plan["tasks"] if t["title"] == "自测-未完成自动任务")
        blocked = False
        try:
            svc.update_task(conn, int(lock_task["id"]), {"completed": True})
        except svc.ApiError as exc:
            blocked = "自动完成" in str(exc)
        ok(blocked, "自动任务未达标时拒绝手动勾选")
        svc.delete_task(conn, int(lock_task["id"]))

        # 7. 所有任务达标后阶段门禁自动完成
        phase_done = next(p for p in svc.get_plan(conn, pid)["phases"] if p["id"] == phase_id)
        ok(phase_done["gate_met"] and phase_done["status"] == "completed" and phase_done["completed_at"], "阶段门禁通过后自动完成")
        ok(phase_done["completed_count"] == 4 and phase_done["test_avg"] == 100.0, "阶段摘要统计任务、均分正确")
        ok(phase_done["notes_done"] == phase_done["notes_total"] and phase_done["notes_total"] > 0, "阶段摘要统计章节笔记进度")

        ok(svc.get_plan(conn, pid)["status"] == "completed", "全部阶段门禁通过后计划自动完成")

        # 8. 导出包含任务备注表
        data = svc.export_json(conn)
        ok("task_deliverables" in data["tables"], "导出包含任务备注表")
        print("PLAN_AUTOMATION_TEST=PASS")
    finally:
        conn.close()
        shutil.rmtree(tmp_dir, ignore_errors=True)


if __name__ == "__main__":
    main()
