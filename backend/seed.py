"""内置章节元数据、默认设置与基线学习计划。"""
from __future__ import annotations

import sqlite3
from datetime import date, timedelta

from .db import get_setting, now_ts, set_setting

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
    """幂等初始化：章节、默认设置与一份从当前时点接续的基线计划。"""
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
            _seed_baseline_plan(conn)
        set_setting(conn, "initial_plan_seeded", "1")
    conn.commit()


def _seed_baseline_plan(conn: sqlite3.Connection) -> None:
    ts = now_ts()
    plan_uid = "seed:baseline:2027h1"
    plan_title = "软件设计师 · 2027 上半年备考计划"
    description = (
        "沿用《软件设计师备考》文档基线：目标 2027 年上半年（预计 5 月下旬），"
        "工作日 2~3 小时、周末 4 小时。四阶段：基础夯实 → 真题强化 → 冲刺模拟 → 临考调整。"
        "已生成的五章资料全部作为未完成待确认内容，自 2026-12-27 起接续推进；"
        "所有任务初始为未完成，可自行调整日期、内容与完成状态。"
    )
    conn.execute(
        "INSERT INTO study_plans(uid,title,description,start_date,end_date,status,source,created_at,updated_at) "
        "VALUES(?,?,?,?,?,?,?,?,?)",
        (plan_uid, plan_title, description, "2026-11-27", "2027-05-22", "active", "baseline", ts, ts),
    )
    plan_id = conn.execute("SELECT last_insert_rowid() AS id").fetchone()["id"]

    phases = [
        ("phase-1", "阶段一 · 基础夯实", "2026-11-27", "2027-02-05",
         "系统学完 12 章，建立知识框架；补学未完成章节并完成日测、周测与错题归档。"),
        ("phase-2", "阶段二 · 真题强化", "2027-02-08", "2027-03-26",
         "上午按章节刷真题，下午四大题型专项训练，周末完成整套上午真题并记录正确率。"),
        ("phase-3", "阶段三 · 冲刺模拟", "2027-03-29", "2027-04-30",
         "每周 2~3 套全真模拟，按机考计时；错题回炉，高频考点集中记忆。"),
        ("phase-4", "阶段四 · 临考调整", "2027-05-03", "2027-05-22",
         "回顾错题本与四大下午题型模板，熟悉机考画图环境，调整作息与心态。"),
    ]
    phase_ids: dict[str, int] = {}
    for idx, (slug, name, start, end, goal) in enumerate(phases, start=1):
        conn.execute(
            "INSERT INTO study_phases(plan_id,uid,name,start_date,end_date,goal,sort_order) VALUES(?,?,?,?,?,?,?)",
            (plan_id, f"{plan_uid}:{slug}", name, start, end, goal, idx),
        )
        phase_ids[slug] = conn.execute("SELECT last_insert_rowid() AS id").fetchone()["id"]

    def phase_for(day: str) -> int:
        if day <= "2027-02-05":
            return phase_ids["phase-1"]
        if day <= "2027-03-26":
            return phase_ids["phase-2"]
        if day <= "2027-04-30":
            return phase_ids["phase-3"]
        return phase_ids["phase-4"]

    tasks: list[dict] = []

    def add(day: str, title: str, description: str = "", *, task_type: str = "study",
            chapter_id: int | None = None, priority: str = "normal", minutes: int = 150,
            phase_slug: str | None = None) -> None:
        if phase_slug:
            phase_id = phase_ids[phase_slug]
        else:
            phase_id = phase_for(day)
        tasks.append(
            {
                "day": day,
                "title": title,
                "description": description,
                "task_type": task_type,
                "chapter_id": chapter_id,
                "priority": priority,
                "minutes": minutes,
                "phase_id": phase_id,
            }
        )

    # 2026-12-27（周日）：系统上线日的整理任务。历史资料均保留为未完成。
    add(
        "2026-12-27",
        "复盘已生成的 5 章资料：标记薄弱点与补学清单",
        "浏览计算机系统、数据结构、操作系统、面向对象、算法五章笔记；在客户端做题后记录真实掌握情况。",
        task_type="review", priority="P1", minutes=120,
    )

    def week_days(monday: str) -> list[str]:
        start = date.fromisoformat(monday)
        return [(start + timedelta(days=i)).isoformat() for i in range(7)]

    weekday_minutes, weekend_minutes = 150, 240

    # 第 5 周：数据库
    week = week_days("2026-12-28")
    items5 = [
        ("数据库（上）：关系模型、关系代数与规范化", "第09章：关系代数、函数依赖、1NF→BCNF；学完做知识点自测。", "study", 9, "P0"),
        ("数据库（中）：SQL 语言", "SELECT、JOIN、聚合、分组、子查询；练熟下午 SQL 填空。", "study", 9, "P0"),
        ("数据库（下）：ER 图、事务与并发", "ER 图转关系模式（1:1 / 1:n / m:n）、事务 ACID、并发问题与封锁。", "study", 9, "P0"),
        ("数据库专项练习：真题精选 + 错题整理", "重点练 ER 图与 SQL 题；错题加入错题本，写清错因。", "practice", 9, "P0"),
        ("数据库周测 + 每周复盘", "完成数据库 40 题周测，记录正确率，并填写每周总结。", "quiz", 9, "P0"),
        ("周末补漏：回看本周错题与薄弱知识点", "重做数据库错题；把仍不熟的概念整理成对比卡。", "review", 9, "P1"),
        ("机考适应：ER 图 / SQL 限时小练", "限时完成 1 组 ER 图与 SQL 练习，熟悉画图和输入。", "practice", 9, "P0"),
    ]
    for i, (title, desc, typ, cid, prio) in enumerate(items5):
        add(week[i], title, desc, task_type=typ, chapter_id=cid, priority=prio,
            minutes=weekday_minutes if i < 5 else weekend_minutes)

    # 第 6 周：软件工程
    week = week_days("2027-01-04")
    items6 = [
        ("软件工程（上）：开发模型与需求工程", "瀑布、原型、螺旋、增量、敏捷等模型对比；需求获取与需求规格说明。", "study", 5, "P0"),
        ("软件工程（中）：软件设计、内聚与耦合", "模块化、抽象、信息隐蔽；内聚与耦合类型排序及设计原则。", "study", 5, "P0"),
        ("软件工程（下）：测试、维护与项目管理", "白盒/黑盒、测试用例、维护类型、项目管理与风险。", "study", 5, "P0"),
        ("软件工程专项练习 + 错题整理", "做软件工程真题；比较易混概念并记录错题。", "practice", 5, "P0"),
        ("软件工程周测 + 每周复盘", "完成软件工程 40 题周测并复盘。", "quiz", 5, "P0"),
        ("周末补漏：测试与内聚耦合对比复习", "重做错题，整理黑白盒测试与内聚/耦合速查表。", "review", 5, "P1"),
        ("限时小练：软件工程选择题", "限时完成一组选择题，检查概念辨析速度。", "practice", 5, "P0"),
    ]
    for i, (title, desc, typ, cid, prio) in enumerate(items6):
        add(week[i], title, desc, task_type=typ, chapter_id=cid, priority=prio,
            minutes=weekday_minutes if i < 5 else weekend_minutes)

    # 第 7 周：结构化开发 + 软件系统分析与设计
    week = week_days("2027-01-11")
    items7 = [
        ("结构化分析：数据流图 DFD 与数据字典", "第06章：基本元素、顶层/0层/1层数据流图、数据字典。", "study", 6, "P1"),
        ("结构化设计：模块结构图、变换与事务分析", "模块扇入扇出、高内聚低耦合、变换分析与事务分析。", "study", 6, "P1"),
        ("软件系统分析与设计：需求分析与系统设计", "第12章：需求分析、系统设计方法、结构化与面向对象综合应用。", "study", 12, "P1"),
        ("DFD 下午题专项 + 真题精选", "练 1~2 道数据流图大题，总结找错与补全清单。", "practice", 6, "P0"),
        ("综合周测：结构化开发 + 系统分析设计", "完成本周综合测试并记录正确率与薄弱点。", "quiz", None, "P1"),
        ("周末补漏：回看 DFD 与模块设计错题", "重做错题，整理数据流图答题模板。", "review", None, "P1"),
        ("画图练习：DFD / 模块结构图", "在机考环境里练一套数据流图与模块图绘制。", "practice", 6, "P1"),
    ]
    for i, (title, desc, typ, cid, prio) in enumerate(items7):
        add(week[i], title, desc, task_type=typ, chapter_id=cid, priority=prio,
            minutes=weekday_minutes if i < 5 else weekend_minutes)

    # 第 8 周：网络与信息安全
    week = week_days("2027-01-18")
    items8 = [
        ("网络体系结构：OSI / TCP-IP 与各层协议", "第10章：七层模型、各层设备与协议、TCP/UDP。", "study", 10, "P0"),
        ("IP 地址、子网划分与路由协议", "IP 分类、子网掩码、CIDR、路由协议对比。", "study", 10, "P0"),
        ("信息安全：加密、认证、数字签名与防护", "对称/非对称、摘要、数字签名、防火墙与常见攻击。", "study", 10, "P0"),
        ("网络与安全真题练习 + 错题整理", "练真题并整理协议与加密算法对比表。", "practice", 10, "P0"),
        ("网络与信息安全周测 + 每周复盘", "完成网络与安全 40 题周测并复盘。", "quiz", 10, "P0"),
        ("周末补漏：回看网络与安全错题", "重做错题，补齐协议与安全概念漏洞。", "review", 10, "P1"),
        ("计算专项：子网划分 / CRC / 加密辨析", "集中练子网划分、CRC 计算与加密算法判断。", "practice", 10, "P0"),
    ]
    for i, (title, desc, typ, cid, prio) in enumerate(items8):
        add(week[i], title, desc, task_type=typ, chapter_id=cid, priority=prio,
            minutes=weekday_minutes if i < 5 else weekend_minutes)

    # 第 9 周：程序设计语言 + 标准化与知识产权
    week = week_days("2027-01-25")
    items9 = [
        ("程序设计语言基础（上）：编译过程、文法与自动机", "第02章：编译各阶段、正规式与有限自动机、语法分析基础。", "study", 2, "P1"),
        ("程序设计语言基础（下）：表达式、传值与语言特性", "前缀/中缀/后缀表达式、传值/传地址、解释与编译。", "study", 2, "P1"),
        ("标准化与知识产权：标准、著作权与专利", "第11章：标准分类、软件著作权、专利与商标保护。", "study", 11, "P2"),
        ("两章合并练习 + 错题整理", "做程序设计语言与知识产权题，整理记忆点。", "practice", None, "P1"),
        ("综合周测：程序设计语言 + 标准化与知识产权", "完成综合周测并记录薄弱点。", "quiz", None, "P1"),
        ("周末补漏：文法/自动机专项", "回看错题，补练文法推导与自动机识别。", "review", 2, "P1"),
        ("专业英语与标准化速记", "背 10 分钟专业英语术语 + 知识产权高频结论。", "review", 11, "P2"),
    ]
    for i, (title, desc, typ, cid, prio) in enumerate(items9):
        add(week[i], title, desc, task_type=typ, chapter_id=cid, priority=prio,
            minutes=weekday_minutes if i < 5 else weekend_minutes)

    # 第 10 周：基础阶段收口
    week = week_days("2027-02-01")
    items10 = [
        ("基础阶段回炉：P0 核心章节错题重做", "优先重做高错误率章节的错题，标注仍不会的题。", "review", None, "P0"),
        ("基础阶段回炉：数据结构与算法专项", "回到第03/08章错题与对比表，重点练复杂度与代码思维。", "review", 3, "P0"),
        ("基础阶段回炉：面向对象、数据库、网络", "三章错题回炉 + 高频概念速记。", "review", None, "P0"),
        ("基础阶段综合模拟：上午 75 题限时", "按 150 分钟限时完成一套上午题，统计正确率。", "exam", None, "P0"),
        ("阶段总结：薄弱点清单 + 真题强化准备", "整理仍有疑问的知识点，标出下一阶段主攻方向。", "summary", None, "P1"),
        ("整理错题本与笔记索引", "归档本阶段错题，完成个人笔记索引。", "review", None, "P1"),
        ("休息调整 + 制定真题强化周计划", "保持节奏，为下一阶段安排整块真题时间。", "review", None, "P1"),
    ]
    for i, (title, desc, typ, cid, prio) in enumerate(items10):
        add(week[i], title, desc, task_type=typ, chapter_id=cid, priority=prio,
            minutes=weekday_minutes if i < 5 else weekend_minutes)

    # 阶段二：真题强化（每周模块 + 周末整卷）
    p2 = [
        ("真题强化启动：梳理上午模块与下午四大题型", "熟悉近 5~10 年真题结构，准备错题本与答题模板。"),
        ("上午分模块真题：计算机系统、程序设计语言、数据结构", "按模块限时刷题，错题归因，回看对应笔记。"),
        ("上午分模块真题：操作系统、软件工程、结构化开发", "按模块限时刷题，重点记录易混概念。"),
        ("上午分模块真题：面向对象、算法、数据库", "按模块限时刷题，输出高频考点清单。"),
        ("上午分模块真题：网络与信息安全、标准化、专业英语", "按模块限时刷题，整理协议与加密对比表。"),
        ("下午题专项：DFD、ER 图、UML、算法 C 代码", "每种题型精练 1~2 道，总结答题步骤与常错点。"),
        ("真题收口：错题回炉 + 完整真题套卷 + 阶段自测", "回顾全部真题错题，完成一套全真套卷并统计薄弱章节。"),
    ]
    for wi, (title, desc) in enumerate(p2):
        monday = date(2027, 2, 8) + timedelta(days=7 * wi)
        add(monday.isoformat(), title, desc, task_type="practice", priority="P0", minutes=weekday_minutes, phase_slug="phase-2")
        add((monday + timedelta(days=5)).isoformat(), f"周末整卷：第 {wi + 1} 套完整上午真题",
            "按 150 分钟限时完成，记录得分与错题章节，形成周报。",
            task_type="exam", priority="P0", minutes=weekend_minutes, phase_slug="phase-2")

    # 阶段三：冲刺模拟
    p3 = [
        ("冲刺第 1 周：全真模拟 + 错题定位", "完成 2~3 套模拟（上午 75 题 + 下午 4 大题），标出失分点。"),
        ("冲刺第 2 周：全真模拟 + 高频考点集中记忆", "模拟后集中复习设计模式、规范化、PV 操作、UML 辨析与加密算法。"),
        ("冲刺第 3 周：全真模拟 + 下午题模板复练", "重练 DFD、ER 图、UML、C 代码四类下午题，保持答题手感。"),
        ("冲刺第 4 周：全真模拟 + 错题本回炉", "只刷高频错题与仍不熟的考点，减少低效翻书。"),
        ("冲刺第 5 周：阶段自测 + 查漏补缺", "统计模拟成绩趋势，补最后的知识漏洞与专业英语。"),
    ]
    for wi, (title, desc) in enumerate(p3):
        monday = date(2027, 3, 29) + timedelta(days=7 * wi)
        add(monday.isoformat(), title, desc, task_type="exam", priority="P0", minutes=weekend_minutes, phase_slug="phase-3")

    # 阶段四：临考调整
    p4 = [
        ("临考第 1 周：错题本回顾 + 四大题型模板", "每天回顾错题与模板，做少量维持手感的练习，不刷新题。"),
        ("临考第 2 周：机考环境适应 + 轻量模拟", "熟悉机考画图与输入，完成 1 套轻量模拟并保持作息。"),
        ("临考周：考前准备与状态调整", "检查证件与考试信息，回顾速记表，调整睡眠与心态。"),
    ]
    for wi, (title, desc) in enumerate(p4):
        monday = date(2027, 5, 3) + timedelta(days=7 * wi)
        add(monday.isoformat(), title, desc, task_type="review", priority="P0", minutes=180, phase_slug="phase-4")

    for idx, task in enumerate(tasks, start=1):
        conn.execute(
            "INSERT INTO plan_tasks(plan_id,phase_id,uid,title,description,task_date,due_date,task_type,chapter_id,"
            "priority,estimated_minutes,status,sort_order,source,created_at,updated_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                plan_id, task["phase_id"], f"{plan_uid}:task:{idx:03d}", task["title"], task["description"],
                task["day"], task["day"], task["task_type"], task["chapter_id"], task["priority"],
                task["minutes"], "pending", idx, "baseline", ts, ts,
            ),
        )


def update_baseline_task_links(conn: sqlite3.Connection) -> None:
    """兼容旧库：当单个章节元数据缺失时不做任何操作（预留升级入口）。"""
    return None
