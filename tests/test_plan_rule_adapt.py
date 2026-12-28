"""P1-3: 任务测试条件默认严格、旧基线兼容适配、题库不足阻塞信息。"""
from __future__ import annotations

import json
import shutil

import pytest

from backend import db as dbm
from backend.services import plans as plans_mod


@pytest.fixture()
def conn(tmp_path, fixture_template_db):
    db_path = tmp_path / "study.db"
    shutil.copy2(fixture_template_db, db_path)
    c = dbm.connect(db_path)
    try:
        yield c
    finally:
        c.close()


def _baseline_task(conn, kind: str = "test"):
    row = conn.execute(
        "SELECT * FROM plan_tasks WHERE source='baseline' AND rule_json LIKE ? ORDER BY id LIMIT 1",
        (f'%"kind": "{kind}"%',),
    ).fetchone()
    assert row, f"fixture 中缺少 baseline {kind} 任务"
    return row


def _rule(chapter_ids, min_questions, allow_auto_adapt):
    return {
        "kind": "test",
        "paper_id": None,
        "require_paper": False,
        "chapter_ids": chapter_ids,
        "min_questions": min_questions,
        "min_score_pct": 60,
        "session_mode": "practice",
        "allow_auto_adapt": allow_auto_adapt,
    }


def _set_rule(conn, task_id, rule):
    conn.execute("UPDATE plan_tasks SET rule_json=? WHERE id=?", (json.dumps(rule, ensure_ascii=False), task_id))
    conn.commit()
    return conn.execute("SELECT * FROM plan_tasks WHERE id=?", (task_id,)).fetchone()


def test_normalize_defaults_strict_and_preserves_explicit_flag(conn):
    raw = _rule([1], 10, False)
    default = plans_mod._normalize_task_rule(
        conn, {"kind": "test", "chapter_ids": [1], "min_questions": 10},
        "practice", None, "新任务", "",
    )
    assert default["allow_auto_adapt"] is False
    assert plans_mod._normalize_task_rule(conn, raw, "practice", None, "严格任务", "")["allow_auto_adapt"] is False
    raw["allow_auto_adapt"] = True
    assert plans_mod._normalize_task_rule(conn, raw, "practice", None, "适配任务", "")["allow_auto_adapt"] is True


def test_strict_mode_blocks_with_shortage_instead_of_auto_adjusting(conn):
    base = _baseline_task(conn, "test")
    row = _set_rule(conn, base["id"], _rule([1], 10, False))
    rule = plans_mod._task_rule(conn, row)
    ev = plans_mod._evaluate_task_rule(conn, row, rule)

    assert ev["met"] is False
    assert ev["status"] == "blocked"
    assert ev["blocked_label"] == "题库不足，待导入 5/10"
    assert "当前 5 题 / 需要 10 题" in ev["blocked_reason"]
    info = ev["test"]
    assert info["available"] == 5
    assert info["min_questions"] == 10
    assert info["planned_min_questions"] == 10
    assert info["adjusted_questions"] is False
    assert info["blocked"] is True
    assert info["blocked_code"] == "question_bank_insufficient"
    assert info["shortage"] == {"available": 5, "required": 10}
    assert ev["requirements"][0]["blocked"] is True
    assert plans_mod._task_dict(conn, row, rule=rule, ev=ev)["blocked_label"] == "题库不足，待导入 5/10"

    with pytest.raises(Exception) as exc:
        plans_mod.start_task_test(conn, row["id"])
    assert "题库不足，待导入" in str(exc.value)


def test_allow_auto_adapt_still_adjusts_and_exposes_adjustment(conn):
    base = _baseline_task(conn, "test")
    row = _set_rule(conn, base["id"], _rule([1], 10, True))
    rule = plans_mod._task_rule(conn, row)
    ev = plans_mod._evaluate_task_rule(conn, row, rule)

    assert ev["status"] != "blocked"
    assert ev["blocked_label"] == ""
    info = ev["test"]
    assert info["adjusted_questions"] is True
    assert info["min_questions"] == 5
    assert info["planned_min_questions"] == 10
    assert info["available"] == 5
    assert "已按可用题量调整" in ev["requirements"][0]["text"]
    task = plans_mod._task_dict(conn, row, rule=rule, ev=ev)
    assert task["test_info"]["adjusted_questions"] is True


def test_legacy_baseline_rule_is_treated_as_adapt_and_backfilled(conn):
    base = _baseline_task(conn, "test")
    raw = json.loads(base["rule_json"])
    assert raw.pop("allow_auto_adapt", None) is True  # 新基线显式带 True
    conn.execute("UPDATE plan_tasks SET rule_json=? WHERE id=?", (json.dumps(raw, ensure_ascii=False), base["id"]))
    conn.commit()

    legacy = conn.execute("SELECT * FROM plan_tasks WHERE id=?", (base["id"],)).fetchone()
    assert plans_mod._task_rule(conn, legacy)["allow_auto_adapt"] is True
    plans_mod._backfill_plan_rules(conn)
    saved = json.loads(conn.execute("SELECT rule_json FROM plan_tasks WHERE id=?", (base["id"],)).fetchone()["rule_json"])
    assert saved["allow_auto_adapt"] is True


def test_new_baseline_rules_carry_explicit_adapt_flag(conn):
    rows = conn.execute(
        "SELECT * FROM plan_tasks WHERE source='baseline'"
    ).fetchall()
    auto = 0
    for row in rows:
        raw = json.loads(row["rule_json"]) if row["rule_json"] else {}
        if raw.get("kind") in ("test", "combo"):
            assert raw.get("allow_auto_adapt") is True, f"基线任务 {row['id']} 缺少显式适配标记"
            auto += 1
    assert auto > 0
