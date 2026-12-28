"""软件设计师 2027 上半年备考：自 2026-12-27 重启的 21 周基线计划。

数据来源与节奏沿用《00_备考总计划.md》《01_每日计划与节奏.md》：
基础夯实 10 周 → 真题强化 5 周 → 冲刺模拟 4 周 → 临考调整 2 周。
每个任务都带可核验的 rule_json：学习笔记需逐章勾选完成；测试需达到题量与得分率；
综合任务需同时达到笔记与测试条件；只有临考准备一类无法自动判定的事项才用手动确认。
"""
from __future__ import annotations

import json
import sqlite3
from datetime import date, timedelta
from typing import Any

from .db import get_setting, now_ts, set_setting

PLAN_UID = "seed:baseline:2027h1"
BASELINE_VERSION = "restart-2026-12-27-v1"
PLAN_START = "2026-12-27"
PLAN_END = "2027-05-22"
PLAN_TITLE = "软件设计师 · 2027 上半年备考计划（12-27 重启版）"
PLAN_DESCRIPTION = (
    "参照原《软件设计师备考》计划的章节顺序与每日节奏，自 2026-12-27 重新起步："
    "基础夯实 10 周（12-27～03-07）→ 真题强化 5 周（03-08～04-11）→ "
    "冲刺模拟 4 周（04-12～05-09）→ 临考调整 2 周（05-10～05-22）。"
    "工作日约 2.5 小时、周末约 4 小时；每个任务都带可核验条件："
    "学习笔记在“知识点”页逐章勾选完成，章节/套卷测试以真实作答成绩自动判定，"
    "综合任务需同时满足笔记与测试条件；只有临考准备一类事项保留手动确认。"
)

_CHAPTER_NAMES = {
    1: "计算机系统", 2: "程序设计语言基础", 3: "数据结构", 4: "操作系统",
    5: "软件工程基础", 6: "结构化开发方法", 7: "面向对象技术", 8: "算法设计与分析",
    9: "数据库技术基础", 10: "网络与信息安全", 11: "标准化与知识产权", 12: "软件系统分析与设计",
}


def _notes_rule(cids: list[int]) -> dict[str, Any]:
    return {"kind": "notes", "chapter_ids": list(cids)}


def _test_rule(
    cids: list[int] | tuple[int, ...] = (), *, min_questions: int = 10,
    score: float = 60.0, mode: str = "practice", paper_id: int | None = None,
    require_paper: bool = False,
) -> dict[str, Any]:
    return {
        "kind": "test", "paper_id": paper_id, "require_paper": bool(require_paper),
        "chapter_ids": [int(x) for x in cids], "min_questions": int(min_questions),
        "min_score_pct": float(score), "session_mode": mode,
        "allow_auto_adapt": True,
    }


def _combo_rule(
    cids: list[int] | tuple[int, ...], *, min_questions: int = 10,
    score: float = 60.0, mode: str = "practice", paper_id: int | None = None,
) -> dict[str, Any]:
    return {
        "kind": "combo", "paper_id": paper_id, "require_paper": False,
        "chapter_ids": [int(x) for x in cids], "min_questions": int(min_questions),
        "min_score_pct": float(score), "session_mode": mode,
        "allow_auto_adapt": True,
    }


def _phase_defs() -> list[dict[str, Any]]:
    gate = {"min_task_pct": 100, "min_avg_score": 60}
    return [
        {
            "slug": "phase-1", "name": "阶段一 · 基础夯实", "start_date": "2026-12-27",
            "end_date": "2027-03-07", "criteria": gate,
            "goal": "从 2026-12-27 重新起步，按原计划章节顺序系统学完 12 章；"
                    "每章笔记逐章勾选，章节练习/日测/周测全部达到题量与得分率目标。",
        },
        {
            "slug": "phase-2", "name": "阶段二 · 真题强化", "start_date": "2027-03-08",
            "end_date": "2027-04-11", "criteria": gate,
            "goal": "上午分模块真题 + 下午四大题型专项，周末整卷限时训练；"
                    "完成 5 套完整上午卷与错题归因。",
        },
        {
            "slug": "phase-3", "name": "阶段三 · 冲刺模拟", "start_date": "2027-04-12",
            "end_date": "2027-05-09", "criteria": gate,
            "goal": "每周全真模拟与错题回炉，复练 DFD / ER 图 / UML / C 代码下午题模板，"
                    "集中记忆高频考点。",
        },
        {
            "slug": "phase-4", "name": "阶段四 · 临考调整", "start_date": "2027-05-10",
            "end_date": "2027-05-22", "criteria": gate,
            "goal": "只做错题本与高频模板，轻量模拟保持手感，熟悉机考画图/输入，调整作息与心态。",
        },
    ]


def build_plan_payload() -> dict[str, Any]:
    phases = _phase_defs()
    tasks: list[dict[str, Any]] = []

    def add(
        day: str, title: str, description: str, task_type: str, cids: list[int],
        rule: dict[str, Any], phase_slug: str, *, priority: str = "P0", minutes: int = 150,
    ) -> None:
        tasks.append({
            "day": day, "title": title, "description": description, "task_type": task_type,
            "chapter_id": int(cids[0]) if cids else None, "priority": priority,
            "minutes": int(minutes), "phase_slug": phase_slug, "rule": rule,
        })

    def add_foundation_week(
        monday: str, label: str, cids: list[int],
        weekdays: list[tuple[int, str, str, str, list[int], dict[str, Any]]],
        *, sat: tuple[str, str, list[int], dict[str, Any]] | None = None,
        sun: tuple[str, str, list[int], dict[str, Any]] | None = None,
    ) -> None:
        start = date.fromisoformat(monday)
        for offset, title, desc, typ, rcids, rule in weekdays:
            add(
                (start + timedelta(days=offset)).isoformat(), title, desc, typ, rcids, rule,
                "phase-1", priority="P0" if typ in ("study", "quiz", "exam") else "P1",
                minutes=150 if offset < 5 else 240,
            )
        if sat is None:
            sat = (
                f"周末补漏：{label}错题重做",
                f"回看本周错题与未达标知识点，重做 {label} 薄弱题，整理易混概念。",
                cids, _test_rule(cids, min_questions=10),
            )
        add((start + timedelta(days=5)).isoformat(), sat[0], sat[1], "review", sat[2], sat[3],
            "phase-1", priority="P1", minutes=240)
        if sun is None:
            sun = (
                f"机考适应：{label}限时小练",
                f"限时完成一组 {label} 练习，训练审题速度与答题节奏。",
                cids, _test_rule(cids, min_questions=10),
            )
        add((start + timedelta(days=6)).isoformat(), sun[0], sun[1], "practice", sun[2], sun[3],
            "phase-1", priority="P1", minutes=240)

    # ── 2026-12-27（周日，重启日）：摸底 + 原计划 W1 的计算机系统（上）──
    add(
        "2026-12-27", "重启备考：完成摸底测试（30 题）",
        "完成系统摸底测试（30 题）；提交后查看成绩、薄弱章节与 AI 评价，作为 12-27 重启基线。",
        "exam", [], _test_rule(paper_id=4, min_questions=30, mode="exam"),
        "phase-1", priority="P0", minutes=120,
    )
    add(
        "2026-12-27", "计算机系统（上）：数据表示、运算与组成",
        "第01章：进位计数制、原码/反码/补码、浮点数、运算器与编码；"
        "完成第 1 章笔记并在“知识点”页勾选本章笔记，再做计算机系统（上）章节练习并达到 60%。",
        "study", [1], _combo_rule([1], min_questions=15, paper_id=5),
        "phase-1", priority="P0", minutes=120,
    )

    # ── 基础夯实：第 1～10 周（原计划 W2→W10 压缩到今天起 10 周）──
    add_foundation_week(
        "2026-12-28", "计算机系统（下）与体系结构", [1],
        [
            (0, "计算机系统（下）：体系结构、存储、总线与可靠性",
             "第01章：CPU 组成、指令流水线、Cache/内存、I/O 与总线、可靠性与性能指标；"
             "完成本章笔记并做计算机系统（下）章节练习达到 60%。",
             "study", [1], _combo_rule([1], min_questions=15, paper_id=6)),
            (1, "计算机系统专项：数据表示、寻址、流水线与可靠性",
             "把原码/反码/补码、浮点数、寻址方式、流水线与可靠性指标串成计算题，完成一组专项练习。",
             "study", [1], _combo_rule([1], min_questions=10)),
            (2, "计算机系统计算专项：寻址、流水线、CRC 与可靠性",
             "集中练计算机系统计算题，记录易错公式和单位换算。",
             "practice", [1], _test_rule([1], min_questions=15)),
            (3, "计算机系统错题回炉与易混概念对比",
             "重做计算机系统错题，对比 Cache、存储器、流水线与可靠性概念。",
             "review", [1], _test_rule([1], min_questions=10)),
            (4, "计算机系统周测（15 题）", "限时完成 15 题章节测试，目标得分率 ≥60%。",
             "quiz", [1], _test_rule([1], min_questions=15, mode="daily")),
        ],
    )
    add_foundation_week(
        "2027-01-04", "操作系统", [4],
        [
            (0, "操作系统（上）：进程、线程、调度、死锁与 PV 操作",
             "第04章：进程状态、线程、调度算法、死锁、PV 操作；完成第 4 章笔记并做操作系统（上）练习达到 60%。",
             "study", [4], _combo_rule([4], min_questions=15, paper_id=7)),
            (1, "操作系统（下）：存储管理、文件系统与设备管理",
             "页式/段式/段页式、虚拟存储、页面置换、文件目录与设备管理；完成对应练习达到 60%。",
             "study", [4], _combo_rule([4], min_questions=15, paper_id=8)),
            (2, "操作系统计算专项：PV 操作、地址转换与磁盘调度",
             "集中练 PV 操作、地址转换、换页与磁盘调度计算题。",
             "practice", [4], _test_rule([4], min_questions=10)),
            (3, "操作系统真题练习 + 错题整理", "做操作系统真题精选，错题加入错题本并写清错因。",
             "practice", [4], _test_rule([4], min_questions=10)),
            (4, "操作系统周测（15 题）", "限时完成 15 题章节测试，目标得分率 ≥60%。",
             "quiz", [4], _test_rule([4], min_questions=15, mode="daily")),
        ],
    )
    add_foundation_week(
        "2027-01-11", "数据结构（上）", [3],
        [
            (0, "数据结构（上）：线性表、栈、队列与串",
             "第03章：顺序/链式存储、栈与队列应用、串的模式匹配；完成第 3 章笔记并做数据结构（上）练习达到 60%。",
             "study", [3], _combo_rule([3], min_questions=15, paper_id=9)),
            (1, "树与二叉树：遍历、线索、哈夫曼树与堆",
             "二叉树的遍历与构造、线索二叉树、哈夫曼编码、堆与并查集；完成一组专项练习。",
             "study", [3], _combo_rule([3], min_questions=10)),
            (2, "线性表、栈、树与二叉树专项练习", "集中刷线性表、栈队列和树/二叉树选择题，记录易错点。",
             "practice", [3], _test_rule([3], min_questions=15)),
            (3, "数据结构（上）错题回炉与复杂度对比", "重做本周错题，比较各类结构的时间/空间复杂度。",
             "review", [3], _test_rule([3], min_questions=10)),
            (4, "数据结构（上）周测（15 题）", "限时完成 15 题章节测试，目标得分率 ≥60%。",
             "quiz", [3], _test_rule([3], min_questions=15, mode="daily")),
        ],
    )
    add_foundation_week(
        "2027-01-18", "数据结构（下）", [3],
        [
            (0, "图：存储结构、遍历、最小生成树与最短路径",
             "邻接矩阵/邻接表、DFS/BFS、Prim/Kruskal、Dijkstra/Floyd、拓扑排序；完成图章节练习达到 60%。",
             "study", [3], _combo_rule([3], min_questions=15, paper_id=10)),
            (1, "查找：顺序、折半、二叉排序树、平衡树与哈希表",
             "各类查找的判定树、平均查找长度、哈希冲突处理；完成查找章节练习达到 60%。",
             "study", [3], _combo_rule([3], min_questions=15, paper_id=11)),
            (2, "排序：插入、交换、选择、归并、基数排序与稳定性",
             "各排序算法过程、复杂度、稳定性与适用场景；完成排序章节练习达到 60%。",
             "study", [3], _combo_rule([3], min_questions=15, paper_id=12)),
            (3, "数据结构（下）综合专项 + 错题整理", "图、查找、排序综合刷题，核对错题原因并整理对比表。",
             "practice", [3], _test_rule([3], min_questions=15)),
            (4, "数据结构（下）周测（15 题）", "限时完成 15 题章节测试，目标得分率 ≥60%。",
             "quiz", [3], _test_rule([3], min_questions=15, mode="daily")),
        ],
    )
    add_foundation_week(
        "2027-01-25", "算法设计与分析", [8],
        [
            (0, "算法设计与分析（上）：复杂度、分治与动态规划",
             "第08章：时间/空间复杂度、分治、动态规划；完成第 8 章笔记与对应练习达到 60%。",
             "study", [8], _combo_rule([8], min_questions=15, paper_id=13)),
            (1, "算法设计与分析（下）：贪心、回溯、近似与 C 代码题",
             "贪心/回溯/近似算法、递归与 C 代码填空；完成算法章节练习达到 60%。",
             "study", [8], _combo_rule([8], min_questions=10)),
            (2, "下午题：算法与 C 代码填空专项", "练 C 语言代码填空与时间复杂度分析，总结常考句式。",
             "practice", [3, 8], _test_rule([3, 8], min_questions=10)),
            (3, "数据结构与算法真题练习 + 错题整理", "做数据结构与算法真题，错题归档。",
             "practice", [3, 8], _test_rule([3, 8], min_questions=15)),
            (4, "数据结构与算法周测（15 题）", "限时完成 15 题综合测试，目标得分率 ≥60%。",
             "quiz", [3, 8], _test_rule([3, 8], min_questions=15, mode="daily")),
        ],
    )
    add_foundation_week(
        "2027-02-01", "面向对象技术", [7],
        [
            (0, "面向对象（上）：类与对象、封装、继承、多态",
             "第07章：面向对象基本概念、类与对象、继承与多态、重载与重写；完成第 7 章笔记并做对应练习达到 60%。",
             "study", [7], _combo_rule([7], min_questions=15, paper_id=14)),
            (1, "面向对象（中）：UML 图与用例/类/状态/序列图",
             "用例图、类图、状态图、序列图、活动图与构件/部署图；完成对应练习达到 60%。",
             "study", [7], _combo_rule([7], min_questions=15, paper_id=15)),
            (2, "面向对象（下）：设计原则与设计模式",
             "单一职责/开闭/里氏替换/依赖倒置/接口隔离、创建型/结构型/行为型设计模式；完成对应练习达到 60%。",
             "study", [7], _combo_rule([7], min_questions=15, paper_id=16)),
            (3, "面向对象 + UML 下午题专项", "练类图、用例图、状态图等下午题，整理答题模板。",
             "practice", [7], _test_rule([7], min_questions=10)),
            (4, "面向对象技术周测（15 题）", "限时完成 15 题章节测试，目标得分率 ≥60%。",
             "quiz", [7], _test_rule([7], min_questions=15, mode="daily")),
        ],
    )
    add_foundation_week(
        "2027-02-08", "数据库技术基础", [9],
        [
            (0, "数据库（上）：关系模型、关系代数与规范化",
             "第09章：关系模型、关系代数、函数依赖、1NF→BCNF；完成第 9 章笔记并做对应练习达到 60%。",
             "study", [9], _combo_rule([9], min_questions=10)),
            (1, "数据库（中）：SQL 语言、连接与子查询",
             "SELECT、JOIN、聚合/分组、子查询、视图与权限；完成对应练习达到 60%。",
             "study", [9], _combo_rule([9], min_questions=10)),
            (2, "数据库（下）：ER 图、事务、并发与恢复",
             "ER 图转关系模式（1:1/1:n/m:n）、事务 ACID、并发问题与封锁、恢复技术；完成对应练习达到 60%。",
             "study", [9], _combo_rule([9], min_questions=10)),
            (3, "数据库真题练习 + 错题整理", "练数据库选择题与 SQL/ER 图题，错题归档。",
             "practice", [9], _test_rule([9], min_questions=10)),
            (4, "数据库技术周测（15 题）", "限时完成 15 题章节测试，目标得分率 ≥60%。",
             "quiz", [9], _test_rule([9], min_questions=15, mode="daily")),
        ],
    )
    add_foundation_week(
        "2027-02-15", "软件工程 + 结构化开发", [5, 6],
        [
            (0, "软件工程（上）：开发模型与需求工程",
             "第05章：瀑布/原型/螺旋/增量/敏捷、需求获取与需求规格说明；完成第 5 章笔记并做对应练习达到 60%。",
             "study", [5], _combo_rule([5], min_questions=10)),
            (1, "软件工程（下）：软件设计、测试、维护与项目管理",
             "模块化、内聚耦合、白盒/黑盒测试、维护类型与项目管理；完成对应练习达到 60%。",
             "study", [5], _combo_rule([5], min_questions=10)),
            (2, "结构化分析：数据流图 DFD 与数据字典",
             "第06章：基本元素、顶层/0层/1层数据流图、数据字典；完成第 6 章笔记并做对应练习达到 60%。",
             "study", [6], _combo_rule([6], min_questions=10)),
            (3, "结构化设计：模块结构图、变换与事务分析",
             "模块扇入扇出、高内聚低耦合、变换分析与事务分析；完成对应练习达到 60%。",
             "study", [6], _combo_rule([6], min_questions=10)),
            (4, "软件工程 + 结构化周测（15 题）", "限时完成 15 题综合测试，目标得分率 ≥60%。",
             "quiz", [5, 6], _test_rule([5, 6], min_questions=15, mode="daily")),
        ],
        sun=("下午题专项：DFD 与模块结构图",
             "完成 DFD 与模块结构图专项练习，总结补全数据流、找错与模块划分的答题步骤。",
             [6], _test_rule([6], min_questions=10)),
    )
    add_foundation_week(
        "2027-02-22", "网络与信息安全", [10],
        [
            (0, "网络体系结构：OSI/TCP-IP 与各层协议",
             "第10章：七层模型、各层设备与协议、TCP/UDP；完成第 10 章笔记并做对应练习达到 60%。",
             "study", [10], _combo_rule([10], min_questions=10)),
            (1, "IP 地址、子网划分与路由协议",
             "IP 分类、子网掩码、CIDR、路由协议对比；完成对应练习达到 60%。",
             "study", [10], _combo_rule([10], min_questions=10)),
            (2, "信息安全：加密、认证、数字签名与防护",
             "对称/非对称加密、摘要、数字签名、防火墙与常见攻击；完成对应练习达到 60%。",
             "study", [10], _combo_rule([10], min_questions=10)),
            (3, "网络与信息安全真题练习 + 错题整理", "做题并整理协议与加密算法对比表。",
             "practice", [10], _test_rule([10], min_questions=10)),
            (4, "网络与信息安全周测（15 题）", "限时完成 15 题章节测试，目标得分率 ≥60%。",
             "quiz", [10], _test_rule([10], min_questions=15, mode="daily")),
        ],
    )
    add_foundation_week(
        "2027-03-01", "程序设计语言 + 标准化与知识产权", [2, 11],
        [
            (0, "程序设计语言（上）：编译过程、文法与自动机",
             "第02章：编译各阶段、正规式与有限自动机、语法分析基础；完成第 2 章笔记并做对应练习达到 60%。",
             "study", [2], _combo_rule([2], min_questions=10)),
            (1, "程序设计语言（下）：表达式、传值与语言特性",
             "前缀/中缀/后缀表达式、传值/传地址、解释与编译；完成对应练习达到 60%。",
             "study", [2], _combo_rule([2], min_questions=10)),
            (2, "标准化与知识产权：标准、著作权与专利",
             "第11章：标准分类、软件著作权、专利与商标保护；完成第 11 章笔记并做对应练习达到 60%。",
             "study", [11], _combo_rule([11], min_questions=10)),
            (3, "程序设计语言 + 标准化与知识产权合并练习",
             "做程序设计语言与知识产权题，整理记忆点。",
             "practice", [2, 11], _test_rule([2, 11], min_questions=10)),
            (4, "程序设计语言 + 标准化综合周测（15 题）",
             "限时完成 15 题综合测试，目标得分率 ≥60%。",
             "quiz", [2, 11], _test_rule([2, 11], min_questions=15, mode="daily")),
        ],
        sat=("基础阶段回炉：P0 核心章节错题重做",
             "重做计算机系统、数据结构、操作系统、面向对象、算法、数据库、网络与安全的高频错题；"
             "按正确率从低到高优先补薄弱章节。",
             [3, 4, 7, 8, 9, 10], _test_rule([3, 4, 7, 8, 9, 10], min_questions=15)),
        sun=("基础阶段综合模拟 + 阶段总结",
             "按 150 分钟限时完成一套上午综合卷（系统会自动选用现有题量最大的套卷）；"
             "提交后统计正确率并列出薄弱章节清单。",
             [], _test_rule(min_questions=75, mode="exam", require_paper=True)),
    )

    # ── 阶段二：真题强化（2027-03-08 ～ 04-11，5 周）──
    p2: list[tuple[str, str, str, str, list[int], dict[str, Any], int]] = [
        ("2027-03-08", "上午分模块真题：计算机系统、程序设计语言、数据结构",
         "按模块限时刷题，错题归因并回看对应笔记。", "practice", [1, 2, 3],
         _test_rule([1, 2, 3], min_questions=15), 150),
        ("2027-03-09", "下午题专项：数据流图 DFD 与结构化设计",
         "精练 DFD 与模块结构图下午题，总结补全数据流和找错步骤。", "practice", [6],
         _test_rule([6], min_questions=10), 150),
        ("2027-03-11", "上午分模块真题：操作系统、软件工程、结构化开发",
         "按模块限时刷题，重点记录易混概念。", "practice", [4, 5, 6],
         _test_rule([4, 5, 6], min_questions=15), 150),
        ("2027-03-13", "周末整卷：第 1 套完整上午真题",
         "按 150 分钟限时完成一套完整上午真题，记录得分与错题章节。", "exam", [],
         _test_rule(min_questions=75, mode="exam", require_paper=True), 240),
        ("2027-03-14", "整卷第 1 套复盘：错题归因与薄弱章节",
         "对照整卷错题定位薄弱章节，重做相关模块练习。", "review", [1, 2, 3, 4, 5, 6],
         _test_rule([1, 2, 3, 4, 5, 6], min_questions=15), 240),
        ("2027-03-15", "上午分模块真题：面向对象、算法、数据库",
         "按模块限时刷题，输出高频考点清单。", "practice", [7, 8, 9],
         _test_rule([7, 8, 9], min_questions=15), 150),
        ("2027-03-16", "下午题专项：数据库设计（ER 图→关系模式 + SQL）",
         "精练 ER 图转换与 SQL 填空下午题，整理答题模板。", "practice", [9],
         _test_rule([9], min_questions=10), 150),
        ("2027-03-18", "下午题专项：UML 建模与设计模式",
         "精练类图/用例图/状态图与设计模式题。", "practice", [7],
         _test_rule([7], min_questions=10), 150),
        ("2027-03-20", "周末整卷：第 2 套完整上午真题",
         "按 150 分钟限时完成一套完整上午真题，记录得分与错题章节。", "exam", [],
         _test_rule(min_questions=75, mode="exam", require_paper=True), 240),
        ("2027-03-21", "整卷第 2 套复盘：错题归因与薄弱章节",
         "复盘整卷错题，重点回炉面向对象、算法与数据库。", "review", [7, 8, 9],
         _test_rule([7, 8, 9], min_questions=15), 240),
        ("2027-03-22", "上午分模块真题：网络与信息安全、标准化、专业英语",
         "按模块限时刷题，整理协议、加密算法与知识产权速记。", "practice", [10, 11],
         _test_rule([10, 11], min_questions=15), 150),
        ("2027-03-23", "下午题专项：算法与 C 代码填空",
         "精练 C 代码填空、递归与复杂度分析题。", "practice", [8],
         _test_rule([8], min_questions=10), 150),
        ("2027-03-25", "上午分模块真题：计算机系统、操作系统专项回炉",
         "回炉计算机系统与操作系统高频错题。", "practice", [1, 4],
         _test_rule([1, 4], min_questions=15), 150),
        ("2027-03-27", "周末整卷：第 3 套完整上午真题",
         "按 150 分钟限时完成一套完整上午真题，记录得分与错题章节。", "exam", [],
         _test_rule(min_questions=75, mode="exam", require_paper=True), 240),
        ("2027-03-28", "整卷第 3 套复盘：错题归因与薄弱章节",
         "复盘整卷错题，回炉计算机系统、程序语言、数据结构、操作系统、软件工程。", "review",
         [1, 2, 3, 4, 5], _test_rule([1, 2, 3, 4, 5], min_questions=15), 240),
        ("2027-03-29", "上午分模块真题：软件工程、结构化开发、程序设计语言",
         "按模块限时刷题，核对内聚耦合、测试与文法概念。", "practice", [2, 5, 6],
         _test_rule([2, 5, 6], min_questions=15), 150),
        ("2027-03-30", "下午题专项：DFD 与模块结构图",
         "精练结构化分析与设计下午题。", "practice", [6],
         _test_rule([6], min_questions=10), 150),
        ("2027-04-01", "真题收口：错题回炉 + 高频考点清单",
         "重做已积累的错题，输出高频考点清单。", "review", [3, 4, 7, 8, 9, 10],
         _test_rule([3, 4, 7, 8, 9, 10], min_questions=15), 150),
        ("2027-04-03", "周末整卷：第 4 套完整上午真题",
         "按 150 分钟限时完成一套完整上午真题，记录得分与错题章节。", "exam", [],
         _test_rule(min_questions=75, mode="exam", require_paper=True), 240),
        ("2027-04-04", "整卷第 4 套复盘：错题归因与薄弱章节",
         "复盘整卷错题，回炉结构化、面向对象、算法、数据库、网络。", "review",
         [6, 7, 8, 9, 10], _test_rule([6, 7, 8, 9, 10], min_questions=15), 240),
        ("2027-04-05", "阶段自测：上午综合模拟（限时）",
         "按 150 分钟限时完成一套上午综合模拟卷，记录成绩趋势。", "exam", [],
         _test_rule(min_questions=75, mode="exam", require_paper=True), 240),
        ("2027-04-06", "下午题综合：DFD、ER 图、UML、C 代码四类联练",
         "四类下午题各练一道，整理统一答题步骤。", "practice", [6, 7, 8, 9],
         _test_rule([6, 7, 8, 9], min_questions=10), 150),
        ("2027-04-08", "错题本回炉：薄弱章节二次练习",
         "只做错题本高频薄弱章节的题，验证是否真正掌握。", "review", [3, 4, 7, 8, 9, 10],
         _test_rule([3, 4, 7, 8, 9, 10], min_questions=15), 150),
        ("2027-04-10", "周末整卷：第 5 套完整上午真题",
         "按 150 分钟限时完成一套完整上午真题，记录得分与错题章节。", "exam", [],
         _test_rule(min_questions=75, mode="exam", require_paper=True), 240),
        ("2027-04-11", "真题强化阶段总结：错题归档与冲刺计划",
         "回顾真题错题与正确率趋势，完成一次综合练习巩固薄弱点。", "review", [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12],
         _test_rule([1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12], min_questions=20), 240),
    ]
    for day, title, desc, typ, cids, rule, minutes in p2:
        add(day, title, desc, typ, cids, rule, "phase-2", priority="P0", minutes=minutes)

    # ── 阶段三：冲刺模拟（2027-04-12 ～ 05-09，4 周）──
    p3: list[tuple[str, str, str, str, list[int], dict[str, Any], int]] = [
        ("2027-04-12", "冲刺第 1 周：全真模拟 + 错题定位",
         "完成一套上午全真模拟并记录失分点。", "exam", [],
         _test_rule(min_questions=75, mode="exam", require_paper=True), 240),
        ("2027-04-14", "错题定位：失分点与高频薄弱章节专项",
         "按模拟失分点选择薄弱章节练习，错题回炉。", "practice", [3, 4, 7, 8, 9, 10],
         _test_rule([3, 4, 7, 8, 9, 10], min_questions=15), 150),
        ("2027-04-18", "冲刺第 1 周复盘：错题本回炉",
         "重做本周模拟与薄弱章节错题，补齐概念漏洞。", "review", [3, 4, 7, 8, 9, 10],
         _test_rule([3, 4, 7, 8, 9, 10], min_questions=15), 240),
        ("2027-04-19", "冲刺第 2 周：全真模拟 + 高频考点集中记忆",
         "完成一套上午全真模拟，集中复习设计模式、规范化、PV 操作、UML 与加密算法。", "exam", [],
         _test_rule(min_questions=75, mode="exam", require_paper=True), 240),
        ("2027-04-21", "高频考点对比：设计模式、规范化、PV 操作、UML 与加密",
         "做高频考点混合练习，整理易混对比表。", "practice", [4, 7, 9, 10],
         _test_rule([4, 7, 9, 10], min_questions=15), 150),
        ("2027-04-25", "冲刺第 2 周复盘：错题高频点速记",
         "回顾本周错题与高频考点，重复易错辨析。", "review", [4, 7, 9, 10],
         _test_rule([4, 7, 9, 10], min_questions=15), 240),
        ("2027-04-26", "冲刺第 3 周：全真模拟 + 下午题模板复练",
         "完成一套上午全真模拟，并复练四类下午题模板。", "exam", [],
         _test_rule(min_questions=75, mode="exam", require_paper=True), 240),
        ("2027-04-28", "下午题模板：DFD / ER 图 / UML / C 代码",
         "四类下午题各练一道，保持答题手感与书写格式。", "practice", [6, 7, 8, 9],
         _test_rule([6, 7, 8, 9], min_questions=10), 150),
        ("2027-05-02", "冲刺第 3 周复盘：下午题模板强化",
         "复盘下午题模板，二次练习错误步骤。", "review", [6, 7, 8, 9],
         _test_rule([6, 7, 8, 9], min_questions=10), 240),
        ("2027-05-03", "冲刺第 4 周：全真模拟 + 错题本回炉",
         "完成一套上午全真模拟，并只刷高频错题。", "exam", [],
         _test_rule(min_questions=75, mode="exam", require_paper=True), 240),
        ("2027-05-05", "阶段自测：查漏补缺与错题重做",
         "做一组覆盖 P0 章节的薄弱点练习，检查是否掌握。", "practice", [1, 3, 4, 7, 8, 9, 10],
         _test_rule([1, 3, 4, 7, 8, 9, 10], min_questions=20), 150),
        ("2027-05-09", "冲刺阶段总结：模拟成绩趋势与薄弱点",
         "整理模拟成绩趋势与错题清单，并通过一组综合练习收口。", "review",
         [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12],
         _test_rule([1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12], min_questions=20), 240),
    ]
    for day, title, desc, typ, cids, rule, minutes in p3:
        add(day, title, desc, typ, cids, rule, "phase-3", priority="P0", minutes=minutes)

    # ── 阶段四：临考调整（2027-05-10 ～ 05-22，2 周）──
    p4 = [
        ("2027-05-10", "临考第 1 周：错题本回顾 + 四大题型模板",
         "回顾错题与四类下午题模板，做少量维持手感的练习。", "review", [6, 7, 8, 9],
         _test_rule([6, 7, 8, 9], min_questions=10), "P0", 150),
        ("2027-05-12", "高频错题回炉：P0 核心章节二次练习",
         "只做错题本高频题，确认薄弱章节是否提升。", "practice", [3, 4, 7, 8, 9, 10],
         _test_rule([3, 4, 7, 8, 9, 10], min_questions=15), "P0", 150),
        ("2027-05-16", "临考第 1 周复盘：模板与速记表",
         "复盘错题和模板，用一组轻量综合练习收口。", "review",
         [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12],
         _test_rule([1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12], min_questions=15), "P1", 240),
        ("2027-05-17", "临考第 2 周：机考环境适应 + 轻量模拟",
         "熟悉机考画图与输入，完成 30 题轻量模拟并保持作息。", "exam", [],
         _test_rule(paper_id=4, min_questions=30, mode="exam"), "P0", 180),
        ("2027-05-19", "错题本最后回炉：只做高频错题",
         "只做已标记的高频错题，不再刷新题。", "review", [3, 4, 7, 8, 9, 10],
         _test_rule([3, 4, 7, 8, 9, 10], min_questions=10), "P1", 150),
        ("2027-05-21", "考前准备：检查证件、作息与心态",
         "检查证件与考试信息，回顾速记表，调整睡眠与心态（手动确认）。", "review", [],
         {"kind": "manual"}, "P1", 60),
    ]
    for day, title, desc, typ, cids, rule, priority, minutes in p4:
        add(day, title, desc, typ, cids, rule, "phase-4", priority=priority, minutes=minutes)

    tasks.sort(key=lambda t: t["day"])
    return {
        "title": PLAN_TITLE, "description": PLAN_DESCRIPTION, "start_date": PLAN_START,
        "end_date": PLAN_END, "status": "active", "source": "baseline",
        "phases": phases, "tasks": tasks,
    }


def _write_children(conn: sqlite3.Connection, plan_id: int, payload: dict[str, Any], ts: str) -> None:
    phase_ids: dict[str, int] = {}
    for idx, ph in enumerate(payload["phases"], start=1):
        cur = conn.execute(
            "INSERT INTO study_phases(plan_id,uid,name,start_date,end_date,goal,criteria_json,sort_order) "
            "VALUES(?,?,?,?,?,?,?,?)",
            (
                plan_id, f"{PLAN_UID}:{ph['slug']}", ph["name"], ph["start_date"], ph["end_date"],
                ph["goal"], json.dumps(ph["criteria"], ensure_ascii=False), idx,
            ),
        )
        phase_ids[ph["slug"]] = int(cur.lastrowid)
    for idx, task in enumerate(payload["tasks"], start=1):
        conn.execute(
            "INSERT INTO plan_tasks(plan_id,phase_id,uid,title,description,task_date,due_date,task_type,chapter_id,"
            "priority,estimated_minutes,status,sort_order,source,rule_json,created_at,updated_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                plan_id, phase_ids[task["phase_slug"]], f"{PLAN_UID}:task:{idx:03d}",
                task["title"], task["description"], task["day"], task["day"], task["task_type"],
                task["chapter_id"], task["priority"], task["minutes"], "pending", idx, "baseline",
                json.dumps(task["rule"], ensure_ascii=False), ts, ts,
            ),
        )


def insert_baseline_plan(conn: sqlite3.Connection) -> int:
    payload = build_plan_payload()
    ts = now_ts()
    cur = conn.execute(
        "INSERT INTO study_plans(uid,title,description,start_date,end_date,status,source,created_at,updated_at) "
        "VALUES(?,?,?,?,?,?,?,?,?)",
        (PLAN_UID, payload["title"], payload["description"], payload["start_date"], payload["end_date"],
         payload["status"], payload["source"], ts, ts),
    )
    plan_id = int(cur.lastrowid)
    _write_children(conn, plan_id, payload, ts)
    set_setting(conn, "baseline_plan_version", BASELINE_VERSION)
    return plan_id


def replace_baseline_plan(conn: sqlite3.Connection, plan_id: int) -> None:
    payload = build_plan_payload()
    ts = now_ts()
    conn.execute("DELETE FROM plan_tasks WHERE plan_id=?", (plan_id,))
    conn.execute("DELETE FROM study_phases WHERE plan_id=?", (plan_id,))
    conn.execute(
        "UPDATE study_plans SET title=?,description=?,start_date=?,end_date=?,status=?,source=?,updated_at=? WHERE id=?",
        (payload["title"], payload["description"], payload["start_date"], payload["end_date"],
         "active", payload["source"], ts, plan_id),
    )
    _write_children(conn, plan_id, payload, ts)


def ensure_baseline_version(conn: sqlite3.Connection) -> None:
    """旧库升级：把基线计划替换为 2026-12-27 重启版（保留其他自建计划）。"""
    if get_setting(conn, "baseline_plan_version", "") == BASELINE_VERSION:
        return
    row = conn.execute("SELECT id FROM study_plans WHERE uid=?", (PLAN_UID,)).fetchone()
    if row:
        replace_baseline_plan(conn, int(row["id"]))
    else:
        insert_baseline_plan(conn)
    set_setting(conn, "baseline_plan_version", BASELINE_VERSION)
