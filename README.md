# 软考学习台 · 软件设计师（中级）备考系统

一套完全运行在本地的备考工作台：以 **SQLite** 为唯一数据源，配套一个无需构建的 **HTML 客户端**，支持刷题、错题复习、知识点查看、学习资料阅读、计划管理、自动化题库入库，以及可选的 **AI 悬浮小窗答疑（可按需检索本地数据库、可预设多套 API 路由并一键切换）**。

- 数据库：`data/study.db`
- 客户端：`http://127.0.0.1:8765`（`run.py` 启动本地 HTTP 服务）
- 零第三方依赖：仅需 Python 3.11+（已在 Windows / Python 3.15 验证）和现代浏览器
- 学习数据只保存在本机 SQLite；只有主动使用 AI 答疑时，提问与所选上下文才会发送到你配置的 AI 服务商

![备考概览](docs/ui-dashboard.png)

## 一、快速开始

在项目目录 `E:\deepseek-workspace\searcher\软考学习系统` 执行：

```powershell
python run.py
```

脚本会依次完成：初始化数据库 → 扫描并同步 `..\软件设计师备考\` 下的 Markdown → 启动服务 → 自动打开浏览器。

常用参数：

```powershell
python run.py --no-open          # 不自动打开浏览器，手动访问 http://127.0.0.1:8765
python run.py --port 8770        # 换端口
python run.py --sync-only        # 只初始化并同步资料，不启动服务
python run.py --no-import        # 启动时不扫描 Markdown
```

首次启动已完成初始化，当前基线：

| 数据 | 数量 |
|---|---:|
| 有效题目 | 344 |
| 知识点 | 113 |
| 文档（笔记、计划、测试、真题等） | 40 |
| 套卷 / 测试集 | 18 |
| 学习计划 | 1（4 个阶段、65 个任务） |

> 初始进度为空：源文档里「已生成/已完成章节」只是资料覆盖范围，不代表你的真实学习进度；请按自己的情况勾选任务、作答与标记掌握度。

## 二、功能一览

| 模块 | 能做什么 |
|---|---|
| 备考概览 | 距考试天数、题目/正确率/错题/知识点统计、今日任务、近 14 天学习记录、章节掌握情况 |
| 套卷测验 | 18 套日测/周测/摸底/真题精选；另可随机练 15 题或自选题库范围组成练习 |
| 题库管理 | 搜索筛选题库；新增、编辑、删除题目；维护解析、难度、章节、标签、分值 |
| 错题本 | 答错自动收录；按复习阶段/到期时间复习；记录错因笔记；标记已掌握/移除 |
| 知识点 | 按章节筛选、阅读全文、更新掌握状态（未学/学习中/已掌握）；可新增、编辑、删除自定义知识点 |
| 学习资料 | 查看学习笔记、计划、周总结、测试卷等 Markdown 文档；支持筛选、编辑、删除、恢复同步 |
| 学习计划 | 查看四阶段计划；按日期/完成状态筛选；新增阶段/任务、编辑、勾选完成、删除 |
| 答题记录 | 查看全部/已完成/进行中记录；进入结果页复盘；对主观题或整卷自评分；删除记录 |
| 设置与数据 | 同步资料、导入自动化 JSON 资料包、导出全部数据 JSON、备份 SQLite 数据库文件、查看数据库统计 |
| AI 答疑 | 右下角悬浮按钮随时呼出小窗，不离开当前页面即可提问；在知识点/题目/错题旁自动带入上下文，选中正文可引用提问；可按需检索本地 SQLite 知识点/题库/错题/资料，回答展示可点击的「参考来源」；可保存多套 OpenAI 兼容 API 路由（地址/模型/密钥/参数），在设置页一键切换或单独测试；对话与来源存入 SQLite，可回看、展开和删除 |

答题交互：

- 客观单选即时判分，答错自动进错题本；支持先标记/暂存作答再提交，结果页可展开逐题解析。
- 主观题（简答、案例、论文等）在结果页展开「自主评分 / 改分」，填写得分与评语；自评分会计入记录得分并回写数据库。
- 所有作答、会话、自评、错题、学习计划进度和知识点掌握度都实时写入 SQLite，刷新页面不丢失。

## 三、目录结构

```text
软考学习系统/
├─ run.py                    # 一键启动（初始化 + 同步 + Web 服务）
├─ backend/
│  ├─ config.py              # 路径、端口、环境变量
│  ├─ db.py                  # SQLite schema 与连接
│  ├─ seed.py                # 章节、初始计划、种子知识点
│  ├─ importer.py            # Markdown 解析导入 + JSON bundle 入库
│  ├─ ingest_cli.py          # 自动化任务入库命令行
│  ├─ services.py            # 业务逻辑（答题判分、错题、计划、统计、导出备份）
│  ├─ retrieval.py           # 只读 SQLite 检索层、8 个模型工具与工具定义
│  ├─ ai.py                  # OpenAI 兼容接口调用、自动检索/工具调用、上下文快照
│  └─ server.py              # 本地 HTTP API + 静态文件服务
├─ web/
│  ├─ index.html             # 单页应用外壳
│  ├─ styles.css             # 视觉样式（响应式、打印样式）
│  ├─ core.js                # 状态、API、Markdown 渲染、导览、备考概览、套卷/题库
│  ├─ practice.js            # 答题会话、结果复盘、自主评分、错题本
│  ├─ ai.js                  # AI 悬浮小窗、选中文字引用、完整页面、历史、设置卡片与多路由管理
│  └─ study.js               # 知识点、资料、计划、记录、设置与数据操作
├─ data/
│  ├─ study.db               # 主数据库（唯一数据源）
│  └─ backups/               # 设置页生成的手动备份
├─ docs/                     # UI 截图
├─ imports/                  # 外部资料包相关的可选目录
└─ .e2e/                     # 端到端测试脚本与临时清理脚本
```

源资料目录是 `E:\deepseek-workspace\searcher\软件设计师备考\`（可用环境变量 `STUDY_SOURCE_DIR` 覆盖）；数据库路径可用 `STUDY_DB_PATH` 覆盖，便于自动化测试。

## 四、数据与备份

- 备份：设置与数据 →「立即备份」，会在 `data/backups/` 生成 SQLite 文件副本。
- 导出：设置与数据 →「导出 JSON」，下载包含题库、笔记、计划、作答、错题本的完整 JSON。
- 导入自动化资料包：设置与数据 →「导入 JSON」，把外部任务生成的 bundle 写入数据库。
- 迁移：复制整个项目目录（或至少 `data/study.db` 与源 Markdown 目录）即可。
- 更新源 Markdown 后：点击设置页或概览页「同步资料」，或运行 `python backend\ingest_cli.py --sync`；同步是幂等更新，重复执行不会产生重复题或重复计划。

## 五、自动化任务接入

用户每日/每周备考自动化任务生成新内容时，需要把内容落入本系统供客户端使用。本项目提供三层入口，自动化任务应优先使用它们，而不是直接改写 SQLite：

### 1. 标准 Markdown 自动扫描（推荐给每日计划/笔记/测试）

沿用 `软件设计师备考` 现有目录结构，把新文件放入：

- 学习笔记/知识点：`04_学习笔记\*.md`
- 日测/周测/模拟/真题精选：`06_测试集\*.md`、`05_真题解析\*.md`
- 计划/周总结等：沿用现有文件命名

然后执行：

```powershell
cd E:\deepseek-workspace\searcher\软考学习系统
python backend\ingest_cli.py --sync
```

会自动识别文档类型、章节、课时/真题题目，并幂等更新题库、套卷与知识点。

### 2. 额外指定 Markdown 文件

未放在源目录或命名不符合约定的测试文件，可以显式指定（可多次）：

```powershell
python backend\ingest_cli.py --markdown "D:\资料\新日测.md" --sync
```

### 3. 结构化 JSON 资料包（适合自动化任务直接产出）

```powershell
python backend\ingest_cli.py --bundle D:\资料\bundle.json
# 或从标准输入
Get-Content D:\资料\bundle.json -Raw -Encoding UTF8 | python backend\ingest_cli.py --bundle -
```

`--bundle` 支持 `questions`、`documents`、`knowledge_points`、`papers`、`plans`（含 `phases` → `tasks`）。所有对象请提供稳定 `uid`，重复执行会更新内容而不会重复入库。文件可带 UTF-8 BOM。

最小示例：

```json
{
  "title": "软件设计师 2027-01-05 日测",
  "questions": [
    {
      "uid": "q:softdes:2027-01-05:001",
      "chapter_id": 1,
      "question_type": "single",
      "stem": "CPU 的主要功能是什么？",
      "options": { "A": "运算与控制", "B": "只存储数据", "C": "只显示图像", "D": "只负责打印" },
      "answer": ["A"],
      "explanation": "CPU 负责运算和控制。",
      "source_type": "auto",
      "tags": ["日测", "计算机系统"]
    }
  ],
  "knowledge_points": [
    { "uid": "kp:softdes:cpu", "chapter_id": 1, "title": "CPU 的组成", "content": "CPU 由运算器、控制器、寄存器等组成。", "importance": "high" }
  ],
  "papers": [
    { "uid": "paper:softdes:2027-01-05", "title": "2027-01-05 日测", "paper_type": "auto", "question_uids": ["q:softdes:2027-01-05:001"], "default_minutes": 30 }
  ],
  "plans": [
    {
      "uid": "plan:softdes:2027-01-05",
      "title": "2027-01-05 每日计划",
      "description": "CPU 复习与日测",
      "start_date": "2027-01-05",
      "end_date": "2027-01-05",
      "status": "active",
      "phases": [
        {
          "uid": "phase:softdes:2027-01-05",
          "name": "今日任务",
          "start_date": "2027-01-05",
          "end_date": "2027-01-05",
          "goal": "完成复习与测试",
          "tasks": [
            { "uid": "task:softdes:2027-01-05:1", "title": "复习 CPU 组成", "task_date": "2027-01-05", "task_type": "study", "chapter_id": 1, "estimated_minutes": 30 }
          ]
        }
      ]
    }
  ]
}
```

说明：

- `chapter_id` 按知识体系编号（1 计算机系统、2 程序设计语言基础、3 数据结构、4 操作系统、5 软件工程、6 结构化开发、7 面向对象、8 算法设计与分析、9 数据库、10 网络与信息安全、11 标准化与知识产权、12 软件系统分析与设计）。
- 选项可写对象 `{A: "..."}` 或数组；答案可为 `["A"]` 或 `"A"`；主观题不提供 `options` 并设置 `question_type: "short"`。
- 计划必须有 `start_date` / `end_date`；每日任务统一放在 `phases[].tasks` 中（没有任务也要保留空的 `phases` 结构以便后续追加）。`papers` 中的 `question_uids` 必须与本资料包或库中 `questions[].uid` 一致。
- 入库命令会输出 JSON 统计。请检查 `errors` 为 `[]`；重复导入同一 uid 时数量保持稳定。
- 自动化生成的选择题/解析仅供参考，请与教程和官方考纲核对后再作为正式依据。

### 4. 定时任务已接入入库要求

本会话的「软件设计师备考」定时任务提示词已追加数据库入库要求：每次生成/更新计划、测试题、笔记或解析后，必须按上面的命令同步入库并报告统计与错误。

> 注意：该定时任务目前处于 **已暂停** 状态（最后更新于 2026-12-27，保持暂停、未擅自恢复）。如需恢复每日 9:00（Asia/Shanghai）自动运行，请在 DSH 的定时任务/日程界面重新启用；恢复后它会自动执行上述入库流程。

## 六、AI 答疑

AI 答疑是可选功能，不配置密钥时不影响本地刷题、错题、计划和知识点等全部功能。

### 配置

打开客户端左侧「设置与数据」→「AI 答疑」卡片：

- **路由预设**：顶部列表显示所有已保存的 API 路由，每条包含名称、是否「当前生效」、可用状态、密钥来源、服务地址、模型、检索方式、回答温度与最大 tokens。每条路由有「测试」「编辑」，非当前路由还可「设为当前」或「删除」；当前生效路由不能删除，需先切换到其他路由。
- **新建路由**：点击「+ 新建路由」，填写路由名称、服务地址 Base URL、模型名称、API Key、回答温度、最大输出 tokens、知识库检索方式，并可勾选「创建后立即设为当前生效路由」。例如可分别保存「本机 Qwen」「DeepSeek 官方」「通义千问网关」三套预设。
- **当前路由表单**：路由列表下方的表单编辑的是当前生效路由。保存后新提问立即使用新的地址、模型、密钥与参数；已有对话的消息和来源仍在，继续追问时使用最新生效的路由。API Key 只保存在本机 SQLite 的 `ai_routes` 表中，保存后页面与接口都不会回显明文，编辑时留空表示不修改，勾选「清除此路由已保存的 API Key」或点击「清除已保存密钥」可删除数据库中的密钥。
- **回答温度 / 最大输出 tokens**：控制回答风格与长度，默认 0.3 / 2000，可按路由分别设置。
- **知识库检索方式**：
  - `自动检索（auto，默认）`：发问时由后端先在本地数据库检索，最多取 5 条资料注入系统提示，兼容任意 OpenAI 兼容模型。
  - `工具调用（tools）`：把 8 个只读检索工具交给模型，由模型根据问题决定调用哪些工具、查几轮；适合支持 Function Calling 的模型。上游不支持 tools 时会自动降级为自动检索。
  - `关闭检索（off）`：不检索本地资料、不展示来源，只使用当前带入的上下文与对话历史。
- 点击「保存 AI 配置」保存当前路由；「测试连接」测试当前生效路由。每条路由旁的「测试」只测试该路由保存的地址、模型与密钥，不切换当前路由。

也可用环境变量覆盖当前生效配置（环境变量优先）：`STUDY_AI_BASE_URL`、`STUDY_AI_MODEL`、`STUDY_AI_API_KEY`（或 `DEEPSEEK_API_KEY`）、`STUDY_AI_RETRIEVAL_MODE`（`auto` / `tools` / `off`）。路由列表「测试」按钮显式指定路由，不受环境变量覆盖。其中 `localhost`、`127.0.0.1`、`::1` 的本机模型服务允许不填 Key；默认 DeepSeek 地址则必须配置密钥后才会标记为“接口已配置”。

### AI 接口连接方式

- **不走浏览器直连**：网页只请求本机后端 `http://127.0.0.1:8765/api/ai/...`；API Key 保存在本机 SQLite 的 `ai_routes` 表（或环境变量），保存后不再回传到页面，由本机 Python 后端代为调用服务商。
- **OpenAI 兼容协议**：`backend/ai.py` 把服务地址拼成 `{Base URL}/chat/completions`（如果 Base URL 已以 `/chat/completions` 结尾则直接使用），以 `POST` 发送 JSON：`model`、`messages`、`temperature`、`max_tokens`、`stream: false`；非空密钥通过 `Authorization: Bearer <API Key>` 请求头发送，读取 `choices[0].message.content` 作为回答，单次请求超时 90 秒。
- **默认服务商**：默认 `Base URL = https://api.deepseek.com/v1`、`model = deepseek-chat`，即 DeepSeek 的 OpenAI 兼容接口；也可改成任何提供相同协议的服务（OpenAI、其他云厂商、Ollama/vLLM 等本机兼容服务）。
- **按需检索本地数据库**：`backend/retrieval.py` 使用只读连接（`PRAGMA query_only=ON`）在 SQLite 中检索四类资料：知识点、题库题目、错题本和学习资料。检索基于关键词与 2/3-gram 模糊匹配并评分，结果包含类型/编号/标题/章节/片段；`auto` 模式只在提问时按需检索，不是向量库、也没有预建全量索引。得到的结果会带 `[1]`、`[2]` 等编号作为模型回答的证据；`auto` 模式把本次检索到的前 5 条作为参考来源返回，`tools` 模式把模型通过工具收集到的来源（最多 6 条）返回。
- **模型工具**：`tools` 模式暴露 8 个只读工具：`search_knowledge`、`search_questions`、`search_documents`、`search_wrong`、`get_knowledge`、`get_question`、`get_document`、`get_wrong`。模型可自主发起工具调用，最多循环 5 轮，超过轮数后要求模型基于已有结果作答；工具只能查询，不能修改数据库。非法参数会作为工具错误返回给模型继续处理，HTTP 400/422 类“不支持 tools”会自动降级为 `auto`。
- **请求里带什么**：每次发送会把系统提示词、当前会话的上下文快照（知识点正文/题目/错因，仅在该会话通过入口带入上下文时）、最近最多 16 条/约 24000 字历史以及本次问题一起发给模型；`auto` 模式会额外附带检索证据。会话与消息落在本地 SQLite，助手消息的来源编号保存在 `ai_messages.sources_json`。小窗里选中文字引用时，会以 `> 引用` 的形式拼入本次问题。
- **当前凭据状态**：系统不内置真实 API Key；需在「设置与数据 → AI 答疑」填写你的服务地址、模型和 Key 后才能使用，测试连接也会实际请求一次模型接口。本机兼容服务（如 Ollama / vLLM / llama.cpp）可留空 Key。

### 切换模型与自选 API 路由

- **切换模型后仍可使用**：检索完全发生在本地 Python 后端与 SQLite 中，不依赖某个云厂商，也不会因为更换模型而失效。`auto` 与 `off` 对任意 OpenAI 兼容模型都可用；`tools` 需要模型支持 Function Calling，不支持时会自动降级到 `auto`。
- **多套路由预设**：在「设置与数据 → AI 答疑 → 路由预设」可保存多套 OpenAI 兼容服务配置，每套独立维护 `Base URL + 模型名称 + API Key + 温度 + max_tokens + 检索方式`。点击「设为当前」后立即切换生效路由；当前路由的表单与「测试连接」操作当前生效路由，每条路由的「测试」则验证该条保存的配置。页面刷新后切换结果保持不变。
- **对话与路由的关系**：路由在每次发送消息时由后端读取当前生效配置，所以同一对话在切换模型后可以继续追问，新消息会发往新的地址与模型；检索仍在本地完成。对话的上下文快照与历史不受路由切换影响。
- **可自选路由地址**：Base URL 可指向 DeepSeek、OpenAI、其他云厂商、本机 Ollama / vLLM，或 One-API / New API 之类的统一网关。本系统负责保存预设并转发 OpenAI 兼容的 Chat Completions 请求；不内置多提供商专属协议、不代理 `stream`、不支持自定义请求头或额外请求体参数。
- **边界**：同一时刻只有一条生效路由；切换是手动操作，不按任务自动选路，也没有失败自动重试到另一条路由或熔断切换。需要统一网关、负载均衡或自动故障转移时，可在外部兼容网关配置，再让本系统指向该网关。每条路由可单独测试；测试不会修改当前生效路由。

### 使用

- 左侧「AI 答疑」进入通用对话。
- **右下角「问 AI」悬浮按钮**可在任意页面打开小窗，继续当前对话或新建对话，不离开正在看的页面；小窗顶部可展开为完整页面、新建或收起，并会记住上次会话，刷新后可恢复。
- 在**知识点正文**、**题库题目卡片**、**答题结果题目**、**错题卡片**点击「问 AI」，会在当前页面直接打开小窗并自动带入对应上下文；在知识点/资料正文中**选中一段文字**后会出现浮动「问 AI」气泡，可把选中内容引用到小窗里继续提问。
- 支持多轮追问；完整页面左侧显示历史对话，首条提问会自动成为对话标题；可在对话内或历史项上删除会话，桌面端与移动端均已适配。
- 上游接口报错时会在对话底部显示错误并保留你的提问，修复配置或稍后可直接重试；不会写入空的 AI 回答。
- AI 回答仅作学习辅助，可能与教程/真题存在出入，请结合参考资料核对。

![AI 悬浮小窗答疑](docs/ui-ai-chat.png)

![AI 回答附带数据库参考来源](docs/ui-ai-retrieval.png)

![多套 AI 路由预设与切换](docs/ui-ai-routes.png)

### 接口与数据

- 路由预设存在 `ai_routes` 表（名称、`base_url`、`model`、密钥、温度、`max_tokens`、`retrieval_mode`、时间），`settings` 表中的 `ai_active_route_id` 指向当前生效路由；旧版本保存在 `settings` 里的单路由 AI 配置会在首次启动时自动迁移为路由 #1，并保留原有地址、模型、参数与密钥。
- 会话存在 `ai_conversations` 表，消息存在 `ai_messages` 表，记录上下文类型/引用/标签/快照、角色、内容和时间；助手消息的来源编号保存在 `sources_json` 字段。
- 后端接口：`GET/POST /api/ai/conversations`、`GET/DELETE /api/ai/conversations/{id}`、`POST /api/ai/conversations/{id}/messages`、`POST /api/ai/test`、`GET /api/ai/sources/{type}/{id}`；多路由接口：`GET/POST /api/ai/routes`、`PUT /api/ai/routes/{id}`、`DELETE /api/ai/routes/{id}`、`POST /api/ai/routes/{id}/activate`、`POST /api/ai/routes/{id}/test`；`GET /api/settings` 只返回 `ai_api_key_set`、来源、当前路由摘要与路由数量，不返回密钥明文。
- 消息接口返回的助手消息带 `sources` 数组，每项含 `index/type/id/title/chapter/snippet`；点击来源时按类型（`knowledge` / `question` / `document` / `wrong`）与编号读取原文详情。
- 使用 AI 时，当前提问、携带的上下文快照及历史对话会发送到你配置的 AI 服务商；请自行评估隐私与费用。若不希望任何内容离开本机，可不配置 AI 或使用本机兼容服务。

## 七、测试记录

- 已通过浏览器端到端脚本 `.e2e/round-02.mjs`（Edge Headless，覆盖概览、套卷、题库 CRUD、单题作答、主观题自评、错题复习/错因笔记/掌握标记、知识点 CRUD 与掌握状态、资料阅读、学习计划增删改勾选、设置、记录、数据库计数与清理）。
- 提交确认修复测试 `.e2e/submit-confirm.mjs` 通过：存在未作答题时，点击“提交试卷”会显示页面内确认框（不再依赖浏览器原生 confirm），取消 / Esc 均不提交，确认后正常提交并显示结果页；测试同时断言全程无原生弹窗、不会提前提交。
- 自动化入库测试：`--bundle` 带 BOM 文件首次导入与重复导入均无错误，题目/知识点/套卷/计划/任务各 1 条，无重复；`--sync` 返回 `errors: []` 且 `*_created: 0`（基线已同步）。
- 服务健康检查：`GET /api/health` 返回有效计数（344 / 113 / 40 / 18 / 1 / 65）。
- AI 答疑后端集成测试 `.e2e/test-ai-backend.py` 全部通过：使用本地模拟 OpenAI 兼容服务验证配置保存与密钥不回显、连接测试、知识点/错题/题目上下文快照、消息落库、上游错误处理与自动清理。
- AI 答疑浏览器端到端测试 `.e2e/round-03-ai.mjs` 通过：验证设置页保存与测试连接、知识点/错题/题目入口在当前页打开小窗并带入上下文、两轮对话与历史携带、错误后恢复、历史列表、小窗展开为完整页面、页面内删除确认与新对话；另验证悬浮按钮开关、选中文字气泡引用、小窗会话 localStorage 记忆与刷新恢复；全程无原生弹窗、页面脚本错误或密钥回显。
- AI 按需检索测试 `.e2e/test-ai-retrieval.py` 全部通过：只读连接下的跨库检索与 scope 过滤、8 个工具定义与执行、四类来源详情接口；后端+模拟服务验证 `auto` 证据注入与来源落库、`off` 不检索、`tools` 多轮工具调用、上游不支持 tools 的自动降级、非法工具参数继续处理、切换模型后仍返回来源。
- AI 检索浏览器端到端测试 `.e2e/round-04-retrieval.mjs` 通过：设置页保存/回显检索模式，知识点小窗提问后展示 5 条参考来源，点击来源打开原文详情，切换到 tools 模式并刷新后保持设置与来源记录。真实本机 `qwen3-8b`（`http://127.0.0.1:8686/v1`，无 Key，auto 模式）已验证能回答并返回来源。
- 多路由后端测试 `.e2e/test-ai-routes.py` 通过（临时数据库 + 本机模拟服务，53 项断言）：旧 settings 自动迁移、密钥保存/清除/不回显、路由 CRUD 与参数校验、名称唯一、单一生效、设置接口兼容、对指定保存路由测试连接、按路由使用自己的模型与密钥、当前路由不可删除等。
- 多路由浏览器端到端测试 `.e2e/round-05-routes.mjs` 通过：在设置页新建并激活路由 A、单独测试、通过小窗对话验证请求走 A；新建未激活路由 B、独立测试、UI 切换为 B 后对话使用 B；编辑当前路由改名称与模型且密钥留空保留原密钥，验证编辑后测试与新对话使用新模型与原密钥；通过页面内确认删除非当前路由、切回原始路由后删除临时路由；清理后回到原始路由与配置。

常用验证命令：

```powershell
# 同步校验（需在项目根目录）
python backend\ingest_cli.py --sync

# 健康检查（服务运行时）
Invoke-RestMethod http://127.0.0.1:8765/api/health

# 重新跑浏览器端到端（需服务运行；脚本会自行启动/使用 Edge，结束后请清理测试数据）
node .e2e\round-02.mjs
node .e2e\submit-confirm.mjs
node .e2e\round-03-ai.mjs
node .e2e\round-04-retrieval.mjs
node .e2e\round-05-routes.mjs
python .e2e\test-ai-backend.py
python .e2e\test-ai-retrieval.py
python .e2e\test-ai-routes.py
python .e2e\cleanup.py
```

## 八、说明与边界

- 考试日期显示为 2027-05-22，是依据历年日程的预测值，请以中国计算机技术职业资格网官方通知为准。
- 当前题库为现有 Markdown 资料的导入结果，AI 生成的题目/原文整理标注为资料内容，不等同于官方真题原文；如发现题目或解析问题，可在题库/知识点/资料页直接编辑修正。
- 页面服务只监听 `127.0.0.1`，不对外网开放；请勿用公网暴露方式共享。
- AI 答疑为可选功能：API Key 仅保存在本机 SQLite，但本机数据库文件本身未加密，请妥善保管 `data/study.db` 及备份文件。使用 AI 时，提问与上下文会通过 HTTPS/HTTP 发送到你配置的服务商。
- 测试脚本 `.e2e/test-ai-backend.py`、`.e2e/test-ai-retrieval.py`、`.e2e/test-ai-routes.py`、`.e2e/round-03-ai.mjs`、`.e2e/round-04-retrieval.mjs`、`.e2e/round-05-routes.mjs` 使用本地模拟服务，不需要真实 API Key。`test-ai-routes.py` 使用临时数据库，不触碰生产数据；其余后端测试通过运行中的本机服务执行并清理测试会话；浏览器测试会自动恢复 AI 设置/当前路由，并清理测试路由、测试会话（请避免在用户正在同时编辑 AI 设置时运行）。
- 若修改了 `backend/server.py` 等后端代码，需要重启 `python run.py` 才会生效；仅修改前端静态文件刷新页面即可。
