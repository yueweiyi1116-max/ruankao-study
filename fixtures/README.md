# 离线演示数据（fixtures）

本目录是仓库自带的**离线演示资料**，用于让刚 clone 项目、还没有外部资料目录 `软件设计师备考/` 和 `data/study.db` 的环境，启动后也能直接看到一套可用的题库、套卷、知识点与学习资料。

- 内容为**原创演示题目与速记**，软件设计师考试风格的入门基础题，**不是历年真题，也不是官方教材原文**，不能替代正式资料。
- 数据与真实资料相互独立：所有演示对象都使用固定且可识别的 uid（`q-demo-*`、`paper-demo-001`、`kp-demo-*`、`doc-demo-*`），不会与外部 Markdown 或自动化生成的内容冲突。
- `fixtures/` 只包含演示数据文件，不包含数据库；学习记录仍写入 `data/study.db`（可用 `STUDY_DB_PATH` 指定到其他位置）。

## 一、包含内容

| 内容 | 数量 | 说明 |
| --- | --- | --- |
| `questions` | 20 道 | 软件设计师风格单选题，选项 A–D，含答案与详细解析；第 1–4 章各 5 题（计算机系统、程序设计语言、数据结构、操作系统），难度 1–3 |
| `papers` | 1 套 | `paper-demo-001`《软件设计师入门演示卷（20题）》，`paper_type` 为 `mock`，建议 30 分钟，引用全部 20 道演示题 |
| `knowledge_points` | 12 条 | 围绕演示题考点整理的 Markdown 知识点，第 1–3 章各 4 条，含摘要与重要度 |
| `documents` | 2 篇 | 《演示速记：计算机系统与程序设计语言》《演示速记：数据结构与操作系统》，`doc_type` 为 `note` |
| `plans` | 0 个 | 刻意不包含计划，避免与 seed 生成的学习计划重复；新库首次启动时由 seed 基线生成 1 个计划、4 个阶段、115 项任务 |

## 二、文件格式

`demo_bundle.json` 是顶层 JSON 对象，与 `backend.importer.ingest_bundle` 的资料包格式一致（`schema` 为 `study.bundle.v1`）：

```json
{
  "schema": "study.bundle.v1",
  "title": "……",
  "questions": [
    {
      "uid": "q-demo-001",
      "chapter_id": 1,
      "question_type": "single",
      "stem": "题干……",
      "options": { "A": "……", "B": "……", "C": "……", "D": "……" },
      "answer": "B",
      "explanation": "详细解析……",
      "difficulty": 1,
      "importance": "normal",
      "source_type": "mock",
      "source_name": "软考学习台离线演示题库",
      "tags": ["计算机系统", "补码", "演示"]
    }
  ],
  "papers": [
    {
      "uid": "paper-demo-001",
      "title": "软件设计师入门演示卷（20题）",
      "paper_type": "mock",
      "chapter_id": null,
      "default_minutes": 30,
      "question_uids": ["q-demo-001", "……"]
    }
  ],
  "knowledge_points": [
    { "uid": "kp-demo-001", "chapter_id": 1, "title": "……", "content": "## Markdown 内容", "summary": "……", "importance": "high", "tags": ["……"] }
  ],
  "documents": [
    { "uid": "doc-demo-001", "doc_type": "note", "title": "……", "chapter_id": 1, "content_md": "# Markdown 内容", "tags": ["……"] }
  ]
}
```

字段说明：

- 题目解析字段名是 **`explanation`**（不是 `analysis`）；`options` 可以用 `{"A": "…", "B": "…", "C": "…", "D": "…"}` 字典或 `["…", "…", "…", "…"]` 列表；`answer` 为正确选项字母（或字母列表，取决于题型）。
- 所有对象都显式给出 **稳定 `uid`**，重复导入时按 uid 更新而不是新增；用户在前端手工改过的题目/知识点/文档会被跳过（`user_modified`），不会被 fixtures 覆盖。
- 目前 20 题分布：第 1 章 5 题、第 2 章 5 题、第 3 章 5 题、第 4 章 5 题；知识点第 1、2、3 章各 4 条。软件工程在 seed 章节中是第 5 章，为了遵守演示题 `chapter_id` 取 1–4 的范围，题目未直接放入第 5 章。

## 三、自动加载规则

`run.py` 的 `bootstrap(sync=True, fixtures=False)` 及默认启动 `python run.py`（不带 `--no-import`）按以下顺序执行：

1. `seed_database`：写入 12 个章节、默认设置与 seed 基线学习计划（幂等）。
2. 扫描外部 Markdown 资料（`import_all`，来源默认是项目上一级的 `软件设计师备考/`，可用 `STUDY_SOURCE_DIR` 覆盖）。
3. **仅当 `sync` 为真、`fixtures/demo_bundle.json` 存在、且此时 `questions` 表仍为空**时，自动调用 `import_fixtures` 导入演示资料。

由此可得：

- **空库首次启动**：自动加载演示数据，界面不会空白。
- **题库已有内容**（例如已有真实资料或克隆了带数据的 `data/study.db`）：默认**不会**导入演示题，也不会改动原有题目、套卷、知识点。
- 自动加载的判断基于**题库是否为空**，而不是 `data/study.db` 是否存在：如果数据库里只有计划/文档但没有题，仍会自动补入演示题。
- `--no-import`：不扫描 Markdown，也不自动导入 fixtures（只做 seed）；但如果同时显式传入 `--fixtures`，仍会导入演示数据。

## 四、手动导入方式

在项目根目录（`run.py` 所在目录）执行。以下命令默认写入 `data/study.db`，如需避免影响现有数据，请先设置 `STUDY_DB_PATH` 指向临时数据库。

```powershell
# 仅同步（seed + 扫描 Markdown + 空库自动 fixtures），不启动 Web 服务
python run.py --sync-only

# 显式导入 fixtures（无论题库是否为空），并同步 Markdown；不启动 Web 服务
python run.py --sync-only --fixtures

# 只做 seed + fixtures，不扫描外部 Markdown；不启动 Web 服务
python run.py --sync-only --no-import --fixtures

# 直接走入库 CLI（只导入演示资料；可与 --sync / --markdown 等叠加）
python -m backend.ingest_cli --fixtures

# 同时同步外部 Markdown 与演示资料
python -m backend.ingest_cli --sync --fixtures
```

- `python run.py --fixtures` 等价于显式加载演示数据后按正常流程启动服务（会启动 Web 服务，默认端口 8765）；不想启动服务时请加 `--sync-only`。
- 运行 `--sync-only` 或 `--fixtures` 后会打印题库、知识点、文档、套卷统计，以及「演示 fixtures」的导入统计。
- 显式 `--fixtures` 在已有真实题库的数据库上**也会导入** 20 道演示题（与真实题并存），请只在确实需要演示数据时使用。

### 覆盖 fixtures 文件路径

`import_fixtures` 默认读取 `fixtures/demo_bundle.json`（基于 `backend.config.FIXTURES_DIR`）。可以用环境变量 `STUDY_FIXTURES_PATH` 指向任意同格式 JSON 文件：

```powershell
$env:STUDY_FIXTURES_PATH = "D:\data\my_bundle.json"
python run.py --sync-only --fixtures
Remove-Item Env:STUDY_FIXTURES_PATH
```

```bash
STUDY_FIXTURES_PATH=/path/to/my_bundle.json python -m backend.ingest_cli --fixtures
```

自动加载同样尊重该环境变量：只要该路径存在且题库为空就会导入。`STUDY_FIXTURES_PATH` 只影响 fixtures 的路径，不影响 `STUDY_DB_PATH`、`STUDY_SOURCE_DIR`。

### 幂等性

- 重复执行 `--sync-only`、`--fixtures` 或 `--sync --fixtures`，题、卷、知识点、文档的数量不会增加（按显式 uid upsert）。
- 导入记录写入 `import_logs`，来源标签为 `fixtures/demo_bundle.json`。
- 从 JSON 中删除某个对象**不会**自动删除数据库中已存在的对应记录；需要清理请重建数据库或手工按 `*-demo-*` uid 删除。

## 五、替换为真实资料

演示数据只是「开箱不空」的兜底，正式备考建议替换为真实资料：

1. **放入真实 Markdown 资料（推荐）**：把资料放进默认来源目录 `软件设计师备考/`（位于项目目录的上一级），或在启动前设置 `STUDY_SOURCE_DIR` 指向你的资料目录。只要同步后能解析出至少 1 道题，题库就非空，默认启动**不会**再自动导入演示题。资料格式与目录约定见根目录 `README.md`。
2. **使用独立的真实数据库**：把学习数据放在新的 `STUDY_DB_PATH`，或从别处获取整理好的 `data/study.db`。只要 `questions` 表非空，演示数据就不会自动进入。
3. **换成自己的演示/入门资料包**：用 `STUDY_FIXTURES_PATH` 指向自定义资料包，或直接修改 `fixtures/demo_bundle.json`（保留 schema 与稳定 uid 即可）。修改后重新 `--fixtures` 会按 uid 更新未标记 `user_modified` 的内容。
4. **只想要演示数据**：使用 `--sync-only --no-import`（不自动导入）或 `--no-import --fixtures`（只加载演示数据）即可避免扫描外部资料。

> 注意：如果真实资料目录中没有解析出任何题目，题库仍为空，默认启动会继续自动加载演示题——这是为了让界面在缺少题库时仍有内容可看。想彻底关闭自动演示加载，请使用 `--no-import`（不带 `--fixtures`）启动。

## 六、不包含 / 不含在 `fixtures` 中的东西

- 不包含 `plans`、`study_plans`、任务或学习进度；这些由 `backend/seed.py` 的基线计划和用户使用过程生成。
- 不包含真实的历年真题、教材扫描件或受版权保护的资料。
- 不包含图片、附件或外部网络依赖；所有内容均为纯 Markdown/JSON 文本，可离线使用。

## 七、相关代码入口

- `backend/importer.py`：`fixtures_path()`、`import_fixtures(conn=None, path=None, source_label="fixtures")`。
- `run.py`：`bootstrap(sync=True, fixtures=False)`、命令行 `--fixtures` / `--no-import` / `--sync-only`。
- `backend/ingest_cli.py`：`python -m backend.ingest_cli --fixtures`。
- `backend/config.py`：`FIXTURES_DIR = PROJECT_DIR / "fixtures"`。

修改 fixtures 后建议至少运行一次临时库自检（设置 `STUDY_DB_PATH` 指向临时路径，避免触碰现有数据）：

```powershell
$env:STUDY_DB_PATH = Join-Path $env:TEMP "study_fixture_check.db"
$env:STUDY_SOURCE_DIR = Join-Path $env:TEMP "no_such_source_dir"
python run.py --sync-only
python run.py --sync-only
# 预期第二次各计数不增加；可用 sqlite3 或 Python 查询 questions / papers / knowledge_points / documents 数量
```
