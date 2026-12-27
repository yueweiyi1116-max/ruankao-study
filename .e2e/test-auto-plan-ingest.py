"""自动化目录入库测试：--sync 自动扫描 08_自动化计划/*.json，新增/更新计划、阶段、任务（临时数据库）。"""
from __future__ import annotations

import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.stdout.reconfigure(encoding="utf-8")

from backend import db as dbm  # noqa: E402


def ok(cond: bool, msg: str):
    if not cond:
        raise AssertionError(msg)
    print(f"  PASS  {msg}")


def main():
    tmp = Path(tempfile.mkdtemp(prefix="study-auto-ingest-"))
    try:
        tmp_db = tmp / "study.db"
        shutil.copy2(ROOT / "data" / "study.db", tmp_db)
        dbm.init_db(tmp_db)
        conn_before = dbm.connect(tmp_db)
        try:
            base_row = conn_before.execute(
                "SELECT * FROM study_plans WHERE uid=?", ("seed:baseline:2027h1",)
            ).fetchone()
            base_before = conn_before.execute(
                "SELECT COUNT(*) c FROM plan_tasks WHERE plan_id=?", (base_row["id"],)
            ).fetchone()["c"]
        finally:
            conn_before.close()

        source = tmp / "source"
        auto_dir = source / "08_自动化计划"
        auto_dir.mkdir(parents=True)

        bundle = {
            "plans": [
                {
                    "uid": "seed:baseline:2027h1",
                    "phases": [
                        {
                            "uid": "seed:baseline:2027h1:phase-1",
                            "tasks": [
                                {
                                    "uid": "auto:test:2026-12-28:add1",
                                    "title": "自动追加：程序语言基础自测",
                                    "description": "自动化追加到既有计划阶段一的测试任务",
                                    "task_date": "2026-12-28",
                                    "due_date": "2026-12-28",
                                    "task_type": "study",
                                    "chapter_id": 2,
                                    "priority": "P1",
                                    "estimated_minutes": 30,
                                    "rule": {
                                        "kind": "test", "chapter_ids": [2], "min_questions": 2,
                                        "min_score_pct": 60, "session_mode": "practice",
                                    },
                                }
                            ],
                        }
                    ],
                },
                {
                    "uid": "plan:auto:daily:2026-12-28",
                    "title": "自动化日计划 · 2026-12-28",
                    "description": "由自动化任务生成的每日计划测试",
                    "start_date": "2026-12-28",
                    "end_date": "2026-12-28",
                    "status": "active",
                    "phases": [
                        {
                            "uid": "phase:auto:daily:2026-12-28:1",
                            "name": "自动化日任务",
                            "start_date": "2026-12-28",
                            "end_date": "2026-12-28",
                            "goal": "完成笔记与自测",
                            "tasks": [
                                {
                                    "uid": "task:auto:daily:2026-12-28:1",
                                    "title": "自动化任务：程序语言基础笔记",
                                    "description": "阅读程序设计语言基础并勾选章节笔记",
                                    "task_date": "2026-12-28",
                                    "due_date": "2026-12-28",
                                    "task_type": "study",
                                    "chapter_id": 2,
                                    "priority": "P0",
                                    "estimated_minutes": 30,
                                    "rule": {"kind": "notes", "chapter_ids": [2]},
                                }
                            ],
                        }
                    ],
                },
            ]
        }
        # 带 UTF-8 BOM 的 JSON，模拟 Windows 自动化任务写出的文件。
        (auto_dir / "2026-12-28-001.json").write_text(
            json.dumps(bundle, ensure_ascii=False, indent=2), encoding="utf-8-sig"
        )

        env = os.environ.copy()
        env["STUDY_DB_PATH"] = str(tmp_db)
        env["STUDY_SOURCE_DIR"] = str(source)
        cmd = [sys.executable, str(ROOT / "backend" / "ingest_cli.py"), "--sync"]

        first = subprocess.run(cmd, cwd=ROOT, env=env, capture_output=True, text=True, encoding="utf-8")
        ok(first.returncode == 0, "--sync 自动扫描执行成功")
        out = json.loads(first.stdout)
        own = out["bundles"]
        ok(own["files"] == ["2026-12-28-001.json"], "自动识别 08_自动化计划 目录中的 JSON")
        ok(own["plans"] == 2 and own["tasks"] == 2 and not own["errors"], "计划/阶段/任务入库统计正确且无错误")

        conn = dbm.connect(tmp_db)
        try:
            auto = conn.execute("SELECT * FROM study_plans WHERE uid=?", ("plan:auto:daily:2026-12-28",)).fetchone()
            ok(auto is not None and auto["title"] == "自动化日计划 · 2026-12-28", "新计划自动写入数据库")
            phases = conn.execute("SELECT * FROM study_phases WHERE plan_id=?", (auto["id"],)).fetchall()
            ok(len(phases) == 1 and phases[0]["name"] == "自动化日任务", "新阶段自动写入数据库")
            tasks = conn.execute("SELECT * FROM plan_tasks WHERE phase_id=?", (phases[0]["id"],)).fetchall()
            ok(len(tasks) == 1 and tasks[0]["title"] == "自动化任务：程序语言基础笔记", "新任务自动写入数据库")
            rule = json.loads(tasks[0]["rule_json"] or "{}")
            ok(rule.get("kind") == "notes" and rule.get("chapter_ids") == [2], "新任务完成规则被保留")
            base = conn.execute("SELECT * FROM study_plans WHERE uid=?", ("seed:baseline:2027h1",)).fetchone()
            base_count = conn.execute("SELECT COUNT(*) c FROM plan_tasks WHERE plan_id=?", (base["id"],)).fetchone()["c"]
            ok(base_count == base_before + 1, f"既有基线计划可被追加任务（{base_before} → {base_before + 1}）")
            added = conn.execute("SELECT * FROM plan_tasks WHERE uid=?", ("auto:test:2026-12-28:add1",)).fetchone()
            ok(added is not None and added["phase_id"] == conn.execute(
                "SELECT id FROM study_phases WHERE uid=?", ("seed:baseline:2027h1:phase-1",)
            ).fetchone()["id"], "追加任务挂到指定既有阶段")
            ok(base["title"].startswith("软件设计师"), "局部更新未覆盖既有计划标题")

            second = subprocess.run(cmd, cwd=ROOT, env=env, capture_output=True, text=True, encoding="utf-8")
            ok(second.returncode == 0, "重复执行 --sync 成功")
            out2 = json.loads(second.stdout)["bundles"]
            pl_count = conn.execute("SELECT COUNT(*) c FROM study_plans").fetchone()["c"]
            task_count = conn.execute("SELECT COUNT(*) c FROM plan_tasks").fetchone()["c"]
            ok(pl_count == 2 and base_count == base_before + 1 and task_count == base_count + 1,
               "重复同步保持幂等，不产生重复计划/任务")
        finally:
            conn.close()
        ok(True, "重复同步返回统计：" + str(out2["plans"]) + " 条计划状态更新")
        print("AUTO_PLAN_INGEST_TEST=PASS")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    main()
