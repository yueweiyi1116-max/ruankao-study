"""P1-1: 计划同步缓存、读路径只读守卫与写路径脏标记。"""
from __future__ import annotations

import shutil
import sqlite3

import pytest

from backend import db as dbm
from backend import services as svc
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


def _first_plan_and_task(c):
    plan = c.execute("SELECT id FROM study_plans ORDER BY id LIMIT 1").fetchone()
    task = c.execute("SELECT id FROM plan_tasks ORDER BY id LIMIT 1").fetchone()
    assert plan and task
    return int(plan["id"]), int(task["id"])


def test_sync_evaluates_each_task_at_most_once(conn, monkeypatch):
    original = plans_mod._evaluate_task_rule
    calls: list[int] = []

    def counted(c, row, rule):
        calls.append(int(row["id"]))
        return original(c, row, rule)

    monkeypatch.setattr(plans_mod, "_evaluate_task_rule", counted)
    svc.sync_plan_progress(conn)

    total = int(conn.execute("SELECT COUNT(*) c FROM plan_tasks").fetchone()["c"])
    assert calls
    assert len(calls) == len(set(calls)), "一次完整同步中同一任务不应被重复求值"
    assert len(calls) <= total


def test_clean_reads_do_not_sync_or_write(conn, monkeypatch):
    svc.sync_plan_progress(conn)
    svc.get_settings(conn)  # 完成可能的一次性路由表准备
    plan_id, task_id = _first_plan_and_task(conn)
    body_calls: list[object] = []
    monkeypatch.setattr(
        plans_mod,
        "_sync_plan_progress_body",
        lambda c, plan_id=None: body_calls.append(plan_id) or 0,
    )
    before = conn.total_changes

    svc.get_dashboard(conn)
    svc.get_stats(conn)
    svc.get_plan(conn, plan_id)
    svc.list_plans(conn, {})
    svc.get_task(conn, task_id)

    assert body_calls == []
    assert conn.total_changes == before


def test_dashboard_clean_read_runs_no_write_statements(conn):
    svc.sync_plan_progress(conn)
    svc.get_dashboard(conn)  # 完成首次计划同步与路由表准备
    statements: list[str] = []
    conn.set_trace_callback(statements.append)
    try:
        svc.get_dashboard(conn)
    finally:
        conn.set_trace_callback(None)

    assert statements
    write_prefixes = (
        "INSERT", "UPDATE", "DELETE", "BEGIN", "COMMIT", "ROLLBACK",
        "CREATE", "ALTER", "DROP", "REPLACE",
    )
    writes = [
        s for s in statements
        if any(s.lstrip().upper().startswith(p) for p in write_prefixes)
    ]
    assert writes == [], "首页干净读请求不应开启写事务或执行 DDL"


def test_dirty_marker_and_source_timestamp_trigger_guard(conn, monkeypatch):
    svc.sync_plan_progress(conn)
    svc.get_settings(conn)
    plan_id, _ = _first_plan_and_task(conn)
    original = plans_mod._sync_plan_progress_body
    calls: list[object] = []

    def counted(c, plan_id_arg=None):
        calls.append(plan_id_arg)
        return original(c, plan_id_arg)

    monkeypatch.setattr(plans_mod, "_sync_plan_progress_body", counted)

    svc.mark_plan_dirty(conn)
    assert dbm.get_setting(conn, plans_mod.PLAN_DIRTY_KEY) == "1"
    svc.get_plan(conn, plan_id)
    assert calls == [None]
    assert dbm.get_setting(conn, plans_mod.PLAN_DIRTY_KEY) == "0"

    svc.get_plan(conn, plan_id)
    assert calls == [None], "干净的读请求不应再次同步"

    conn.execute(
        "UPDATE questions SET updated_at='2099-01-01T00:00:00+08:00' "
        "WHERE id=(SELECT id FROM questions WHERE active=1 LIMIT 1)"
    )
    conn.commit()
    svc.list_plans(conn, {})
    assert len(calls) == 2, "数据源更新时间晚于 plan_synced_at 时应触发同步"


def test_missing_sync_marker_triggers_sync_without_source_timestamps(conn, monkeypatch):
    conn.execute(
        "DELETE FROM settings WHERE key IN (?,?,?)",
        (
            plans_mod.PLAN_DIRTY_KEY,
            plans_mod.PLAN_SYNCED_AT_KEY,
            plans_mod.PLAN_SYNCED_DAY_KEY,
        ),
    )
    monkeypatch.setattr(plans_mod, "_max_plan_source_ts", lambda c: "")
    assert plans_mod._plan_sync_needed(conn) is True


def test_write_path_marks_dirty_and_guard_clears_it(conn):
    svc.sync_plan_progress(conn)
    plan_id, _ = _first_plan_and_task(conn)
    qid = int(conn.execute("SELECT id FROM questions WHERE active=1 LIMIT 1").fetchone()["id"])

    svc.update_question(conn, qid, {"stem": "同步脏标记测试题干"})
    assert dbm.get_setting(conn, plans_mod.PLAN_DIRTY_KEY) == "1"

    svc.get_plan(conn, plan_id)
    assert dbm.get_setting(conn, plans_mod.PLAN_DIRTY_KEY) == "0"


def test_internal_plan_settings_not_exposed(conn):
    svc.sync_plan_progress(conn)
    settings = svc.get_settings(conn)
    for key in plans_mod.PLAN_INTERNAL_SETTING_KEYS:
        assert key not in settings


def test_immediate_transaction_blocks_competing_writer(tmp_path):
    db_path = tmp_path / "lock.db"
    dbm.init_db(db_path)
    c1 = dbm.connect(db_path)
    c2 = dbm.connect(db_path)
    try:
        c2.execute("PRAGMA busy_timeout = 50")
        ctx = svc.transaction(c1, immediate=True)
        ctx.__enter__()
        try:
            with pytest.raises(sqlite3.OperationalError):
                c2.execute("INSERT INTO settings(key,value) VALUES('lock_probe','1')")
                c2.commit()
        finally:
            ctx.__exit__(None, None, None)
    finally:
        c1.close()
        c2.close()
