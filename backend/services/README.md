# backend/services 包

原单体 `backend/services.py` 按“核心 + 六个业务域”拆分。`backend/server.py`、`ai.py`、
`evaluation.py`、`retrieval.py` 仍通过 `from . import services as svc` 使用，全部旧名字由
`backend/services/__init__.py` 统一 re-export（含内部 helper 与常量），行为与返回结构不变。

## 模块划分

| 模块 | 职责 |
| --- | --- |
| `core.py` | 领域常量（`TASK_RULE_KINDS`、`TASK_AUTO_KINDS`、`TASK_TYPE_LABELS`、`PHASE_STATUS_LABELS`、`PLAN_STATUSES`、`TASK_STATUSES`、`AI_RETRIEVAL_MODES`、`AI_THINKING_MODES` 等）、`ApiError`、日期/数值/规范化通用 helper、共享事务管理器 `transaction(conn)` |
| `chapters.py` | 章节 `chapters`、知识点 `knowledge_points`、文档 `documents` |
| `questions.py` | 题库 `questions`、套卷 `papers` / `paper_questions` |
| `sessions.py` | 答题会话 `quiz_sessions` / `session_questions`、作答 `attempts`、归档 `exam_archives`、评测快照与错题同步 |
| `wrongbook.py` | 错题本 `wrong_book`（列表/统计/增删改/移除答对题目） |
| `plans.py` | 任务规则（`_normalize_task_rule` / `_evaluate_task_rule` / `_test_requirement` 等）、计划、阶段、任务、交付物、进度同步 |
| `ai_routes.py` | AI 路由、`settings`、统计/仪表盘、同步导入导出、备份 |

跨域调用统一在函数内部延迟导入（`from .plans import sync_plan_progress` 等），模块顶层只依赖
`core`，避免循环导入。`__init__.py` 按固定顺序导入各子模块并导出全部 `__all__`。

## 事务用法 `transaction(conn)`

`transaction` 是 `contextlib.contextmanager` 生成器上下文管理器：

```python
from .core import transaction

def do_write(conn, ...):
    with transaction(conn):
        conn.execute("UPDATE ...", ...)
        conn.execute("INSERT ...", ...)
    # 正常退出已自动 commit；异常自动 rollback 并原样重抛
```

语义：

- **最外层**（连接当前不在事务中）：执行 `BEGIN`；成功退出自动 `COMMIT`，抛出异常
  （含 `BaseException`）自动 `ROLLBACK` 后原样重抛，不吞异常、不改变 `ApiError` 语义。
- **嵌套**（内层再次 `with transaction(conn)`，或调用方已手动 `BEGIN`）：改用
  `SAVEPOINT` / `RELEASE SAVEPOINT`；内层异常回滚到保存点并重抛，由外层决定整体提交或回滚；
  内层成功只释放保存点，不提前提交外层事务。
- 因此可组合调用：`add_task` → `_insert_task`；`sync_plan_progress` → `_backfill_plan_rules`；
  `update_settings` → `get_ai_route_config` → `_ai_routes_ready` 等均安全嵌套。

## 事务覆盖范围

- `chapters.py`：`set_chapter_notes`、`create_knowledge`、`update_knowledge`、
  `delete_knowledge`、`create_document`、`update_document`。
- `questions.py`：`create_question`、`update_question`、`delete_question`。
- `sessions.py`：`archive_session`、`create_session`、`save_answer`、`grade_attempt`
  （评分/重算/错题同步）、`submit_session`（补答/结算/错题同步）、`delete_session`；
  归档与 `sync_plan_progress` 在各自事务中，必要时互相嵌套为保存点。
- `wrongbook.py`：`add_wrong_book`、`update_wrong_book`、`delete_wrong_book`、
  `remove_correct_wrong_book`。
- `plans.py`：`_backfill_plan_rules`、`sync_plan_progress`、`create_plan`、`update_plan`、
  `delete_plan`、`add_task`（`_insert_task`）、`update_task`、`delete_task`、`add_phase`、
  `update_phase`、`delete_phase`、`save_task_deliverable`。
- `ai_routes.py`：`_ai_routes_ready`（建表/迁移）、`_active_ai_route_row` 的补齐写入、
  `create_ai_route`、`update_ai_route`、`activate_ai_route`、`delete_ai_route`、`update_settings`。

`core.py` 的 `transaction` 自身在最外层结束处是唯一保留的 `conn.commit()`；业务写函数不再直接
调用 `conn.commit()`。只读查询函数不开启事务（`sync_plan_progress` 等带修复写入的读取路径会
经 `transaction` 自行提交）。

## 任务规则降级说明（`_normalize_task_rule`）

`paper_id` 缺失（空/0）时沿用原有 `require_paper` 与章节推断逻辑。`paper_id` 有值但对应套卷不存在
（或编号类型非法）时不再抛 404，而是：清空 `paper_id`、`require_paper=False`，在规则中标记
`paper_fallback="no_review"` 与 `fallback_reason`（原套卷不可用……已降级为无套卷复习），优先使用
显式 `chapter_ids`，其次从标题/描述/任务 `chapter_id` 推断章节；无章节时 `_test_requirement`
返回 `blocked=True` 并附带清晰原因。`kind` 始终是合法 `TASK_RULE_KINDS` 之一。
