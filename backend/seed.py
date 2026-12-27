"""内置章节元数据、默认设置与基线学习计划。"""
from __future__ import annotations

import sqlite3

from .db import get_setting, now_ts, set_setting
from .plan_baseline import ensure_baseline_version, insert_baseline_plan

CHAPTERS = [
    (1, "计算机系统", "P1", "8~12", "数据表示、运算、计算机组成、体系结构、存储、总线、可靠性、流水线"),
    (2, "程序设计语言基础", "P1", "4~6", "编译与解释、词法/语法/语义分析、文法与自动机、语言特性"),
    (3, "数据结构", "P0", "8~12", "线性表、栈与队列、树与二叉树、图、查找、排序"),
    (4, "操作系统", "P0", "8~10", "进程与线程、调度、死锁、PV 操作、存储管理、文件与设备"),
    (5, "软件工程基础", "P0", "10~13", "开发模型、需求工程、软件设计、测试、维护、项目管理"),
    (6, "结构化开发方法", "P1", "3~5", "结构化分析、数据流图 DFD、数据字典、结构化设计"),
    (7, "面向对象技术", "P0", "10~13", "面向对象概念、UML 图、设计模式，上午与下午 UML 题"),
    (8, "算法设计与分析", "P0", "5~8", "复杂度分析、分治、动态规划、贪心、回溯、C 代码题"),
    (9, "数据库技术基础", "P0", "8~10", "关系代数、SQL、规范化、ER 图转关系模式、事务与并发"),
    (10, "网络与信息安全", "P0", "8~10", "OSI/TCP-IP、IP 与子网、路由、加密认证、安全防护"),
    (11, "标准化与知识产权", "P2", "3~5", "标准分类、软件著作权、专利、商标与商业秘密"),
    (12, "软件系统分析与设计", "P1", "3~5", "需求分析、系统设计方法、DFD/ER/UML 综合应用"),
]

DEFAULT_SETTINGS = {
    "exam_name": "软件设计师（中级）",
    "exam_date": "2027-05-22",
    "exam_date_note": "2027 年上半年场次，预计 5 月下旬；以官方通知为准。",
    "weekday_minutes": "150",
    "weekend_minutes": "240",
    "daily_question_goal": "15",
    "ai_base_url": "https://api.deepseek.com/v1",
    "ai_model": "deepseek-chat",
    "ai_temperature": "0.3",
    "ai_max_tokens": "2000",
    "ai_retrieval_mode": "auto",
}


def seed_database(conn: sqlite3.Connection) -> None:
    """幂等初始化：章节、默认设置、基线计划；升级旧基线为 12-27 重启版。"""
    for cid, name, priority, weight, desc in CHAPTERS:
        conn.execute(
            "INSERT INTO chapters(id,name,priority,weight,description,sort_order) VALUES(?,?,?,?,?,?) "
            "ON CONFLICT(id) DO UPDATE SET name=excluded.name, priority=excluded.priority, "
            "weight=excluded.weight, description=excluded.description, sort_order=excluded.sort_order",
            (cid, name, priority, weight, desc, cid),
        )
    for key, value in DEFAULT_SETTINGS.items():
        if conn.execute("SELECT 1 FROM settings WHERE key=?", (key,)).fetchone() is None:
            set_setting(conn, key, value)
    if get_setting(conn, "initial_plan_seeded", "") != "1":
        if conn.execute("SELECT 1 FROM study_plans LIMIT 1").fetchone() is None:
            insert_baseline_plan(conn)
        set_setting(conn, "initial_plan_seeded", "1")
    ensure_baseline_version(conn)
    conn.commit()


def update_baseline_task_links(conn: sqlite3.Connection) -> None:
    """兼容旧库：任务链接由 services 动态计算，无需落库。"""
    return None
