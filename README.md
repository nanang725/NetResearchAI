# NetResearch AI

**面向计算机网络与人工智能交叉研究的证据优先科研助手**

2026 第九届传智杯全国大学生数智创新与 AI 应用大赛
AI 大模型创新应用挑战赛（个人赛）参赛作品

GitHub：<https://github.com/nanang725/NetResearchAI>

当前正式版本：**v0.5.0**

## 1. 项目简介

NetResearch AI 是一套面向科研阅读、检索、分析和研究交付的本地优先工作台。系统将 PDF 文献管理、结构化解析、混合检索、RAG 问答、多文献证据综述、学术写作辅助、外部文献发现、自主科研 Agent 和科研知识图谱整合在同一套前后端系统中。

项目的核心原则是 **Evidence-first：证据优先**。论文问答、综述、Agent 报告和知识图谱节点均尽量回溯到真实论文、页码、Chunk 和原文证据。系统不通过模拟论文、伪造引用或不可追溯的结论补足结果。

## 2. 项目背景与解决的问题

科研人员在进行文献调研时，通常需要在 PDF 阅读器、论文数据库、笔记工具、通用聊天机器人和写作软件之间来回切换，并面对以下问题：

1. PDF 内容难以结构化，表格、章节、参考文献与页码信息容易丢失。
2. 通用大模型容易生成无法核验的论文结论。
3. 关键词检索缺乏语义能力，纯向量检索又可能忽略精确术语。
4. 多篇论文的方法、结果、结论和局限难以横向比较。
5. 文献调研任务步骤多，过程难以恢复和审计。
6. 跨论文实体、方法和关系缺乏可追溯的结构化表达。

NetResearch AI 通过本地论文数据库、Chroma 向量索引、BM25 与 BGE-M3 混合检索、外部大模型和可审计任务机制，构建从“论文导入”到“证据研究交付”的完整链路。

## 3. 建设目标

- 保留论文页码、Chunk、原文和参考文献，避免脱离证据的问答。
- 将本地全文检索与外部学术来源检索明确区分。
- 支持多文献比较和结构化综述，而不是只生成单篇摘要。
- 为研究 Agent 提供可编辑计划、只读工具、预算控制和失败恢复。
- 建立可回溯的科研实体与跨论文关系图谱。
- 使用 SQLite、Chroma 和文件系统构建可在个人电脑运行的轻量科研系统。
- 保证结果、来源、持久化状态和功能边界能够被评审复核。

## 4. 版本演进

| 版本 | 主要能力 | 代表提交 |
|---|---|---|
| 工程基础 | PDF 上传、SHA-256 去重、文本提取、关键词检索 | `eb1147c` |
| 检索与问答原型 | 页码证据检索、DeepSeek 接入、RAG 问答 | `2ccea2a`、`f9d73ec` |
| v0.1.0 | 论文管理、解析、BM25 + BGE-M3 混合检索、基础问答 | `40a0be4` |
| 智能上下文阶段 | 多轮上下文、意图识别、证据相关性过滤 | `18eaa75` |
| v0.2.0 | 接口整理、运行文档、稳定性和错误处理 | `d93014f` |
| v0.2.x | 批量导入、OCR、页级检查点、版本关系、索引一致性修复 | `7db831d` |
| v0.3.0 | 文献发现、引用图谱预览、多文献综述、写作辅助、结构化阅读与翻译、CSV 分析 | `c87b602` |
| v0.4.0 | 自主科研 Agent、计划编辑、租约恢复、Generation fencing、运行时证据校验 | `98e691b`、`8319cd1` |
| v0.5.0 | 科研实体与关系图谱、PageRank、方法比较、关系路径、研究空白、Agent 图谱工具 | `1bb14e8` |

## 5. 完整功能模块

| 模块 | 能力 | 当前状态 |
|---|---|---|
| 论文库 | PDF 上传、去重、列表、详情、删除、批量导入、版本关系 | 已实现并长期使用 |
| PDF 解析 | 按页文本、章节、表格、公式文本、图片元数据、References | 已实现；复杂 OCR 仍需环境验收 |
| 检索 | BM25、BGE-M3、RRF 混合检索、单篇/全库范围 | 已实现并有自动化测试 |
| 论文问答 | 证据模式与通用知识模式、上下文追问、来源标签 | 已实现；LLM 依赖外部 API |
| 结构化阅读 | 页面、元素、引用定位、中英双向翻译 | 已实现；翻译结果不持久化 |
| 多文献综述 | 2～5 篇论文、四维比较、Future Work、页码/Chunk 引用 | 已实现 |
| References | 本地元数据与 Chunk 校验，不补写未知字段 | 已实现基础能力 |
| CSV 分析 | 字段类型、统计、缺失值、图表数据 | 已实现轻量闭环 |
| 文献发现 | arXiv 搜索、收藏、PDF 入库、关键词追踪 | 已实现手动闭环 |
| 每日推荐 | 研究兴趣、每日 arXiv 批次、已读与导入状态持久化 | 已实现 MVP |
| 自主 Agent | 计划草稿/编辑/确认、DAG、工具白名单、预算、恢复、报告 | 已实现 v0.4 闭环 |
| 科研知识图谱 | 8 类实体、10 类关系、证据边、PageRank、路径、空白与论文明确局限/未来方向 | 已实现 v0.5 MVP |
| 引用图谱 | 本地 Reference 匹配、引用边、PageRank | 已实现；真实库 CitationEdge 当前为 0 |
| 版本比较 | 论文版本登记、差异、保留版本 | 后端与库内操作已实现，独立页面未完成 |

## 6. 系统总体架构

```mermaid
flowchart TB
  UI[Vue 3 科研工作台] --> API[FastAPI API]
  API --> PAPER[论文与导入服务]
  API --> RAG[检索与问答服务]
  API --> REVIEW[多文献综述服务]
  API --> DISCOVERY[文献发现与每日推荐]
  API --> AGENT[Research Agent]
  API --> KG[科研知识图谱]

  PAPER --> PDF[PDF/OCR 解析]
  PDF --> SQL[(SQLite)]
  PAPER --> FILES[PDF 文件存储]
  PAPER --> CHROMA[(Chroma 向量索引)]
  RAG --> BM25[BM25]
  RAG --> BGE[BGE-M3 本地向量模型]
  RAG --> LLM[OpenAI-compatible 外部大模型 API]
  REVIEW --> LLM
  AGENT --> LLM
  AGENT --> RAG
  AGENT --> REVIEW
  AGENT --> KG
  KG --> SQL
  KG --> CHUNKS[页面与 Chunk 证据]
  CHUNKS --> SQL
```

总体架构图源文件见 [项目总体架构图.mmd](submission/2026_传智杯省赛/项目总体架构图.mmd)。

## 7. 技术栈

### 前端

- Vue 3
- TypeScript
- Vite 6
- Vue Router
- Element Plus
- ECharts
- Axios
- marked

### 后端

- Python 3.11 / 3.12
- FastAPI
- Uvicorn
- Pydantic 2
- SQLAlchemy 2
- SQLite
- PyMuPDF
- rank-bm25
- jieba
- sentence-transformers / BGE-M3
- ChromaDB
- OpenAI Python SDK，通过 OpenAI-compatible 接口访问外部 LLM
- pytest

### 运行环境

- Windows 10/11
- Tesseract OCR 可选，用于扫描页
- Node.js 20+ 用于构建，Node.js 24+ 用于直接执行 TypeScript 前端测试

## 8. 数据库与向量检索架构

### SQLite

SQLite 保存论文元数据、页面、结构化元素、Chunk、导入任务、引用关系、Agent Run/Node/ToolCall/Evidence、知识图谱节点/边和推荐记录。

主要表族：

- `papers`、`paper_pages`、`paper_elements`、`paper_chunks`
- `paper_import_jobs`、`paper_import_items`
- `citation_references`、`citation_edges`
- `research_agent_runs`、`research_agent_nodes`、`research_agent_tool_calls`、`research_agent_evidence`
- `knowledge_nodes`、`knowledge_edges`、`knowledge_extraction_runs`
- `external_papers`、`daily_recommendation_batches`、`daily_recommendation_items`

### Chroma

每个可索引 Chunk 使用稳定 ID 写入 Chroma，metadata 包含论文 ID、页码、内容哈希、关键元数据指纹和索引 schema 版本。索引审计区分缺失、过期、历史旧索引、无法验证和孤立向量。

### 混合检索

检索链路为：

`查询 -> BM25 关键词检索 + BGE-M3 向量检索 -> RRF 融合 -> 论文范围与证据过滤 -> LLM 回答`

当向量检索失败时，系统可以保留 BM25 单路结果，不将失败伪装为成功。

## 9. 大模型接入方式

生成式大模型通过 OpenAI-compatible API 接入，默认配置为 DeepSeek：

- `LLM_API_KEY`
- `LLM_BASE_URL=https://api.deepseek.com/v1`
- `LLM_MODEL_NAME=deepseek-chat`

说明：

- 生成式大模型运行在外部 API，不是本地 GPU 大模型。
- BGE-M3 是本地向量模型，只负责文本嵌入，不属于生成式 LLM。
- 未配置 `LLM_API_KEY` 时，需要模型的问答、综述、翻译和报告功能不可用或使用明确降级路径。

## 10. Agent 架构

Research Agent 采用“计划草稿 -> 用户确认 -> 持久化节点执行 -> 证据校验 -> 报告”的生命周期。

核心机制：

- 结构化 Planner 和 DAG 校验。
- 计划版本、节点依赖、完成条件与输入输出定义。
- 只读工具白名单和 Pydantic 参数/输出校验。
- 工具调用、节点状态、证据和 Artifact 持久化。
- SQLite 租约、心跳、过期接管和 Global concurrency limit。
- Generation fencing 防止旧 Worker 覆盖新执行状态。
- LLM、工具、arXiv 调用和总运行时间预算。
- 已完成节点输出复用，中断任务可恢复。
- 本地全文证据、外部摘要证据和元数据严格区分。
- 本地检索保留 BM25、BGE-M3 与 RRF 的宽召回结果，再对候选 Chunk 做内容级语义判断；判断结果分为直接相关、部分相关、不确定和无关，不设置未经校准的相似度硬阈值。
- 语义判断由现有 DeepSeek API 批量完成；API、预算或结构失败时保留 `uncertain`，不会丢弃候选或终止任务。候选原文、页码和 Chunk 定位仍由 SQLite 运行时校验。
- 只有至少两篇直接相关论文才执行多论文比较；单篇直接相关时自动切换到单篇证据分析。综述引用校验失败后自动降级为单篇分析，不中断其余独立研究路径。
- 单篇分析严格校验 `C#` 本地引用；模型不可用、返回不完整或引用无效时，退化为未改写的原文 Chunk 摘录。
- 最终报告显式标注“论文证据 / Agent 归纳 / 范围说明”以及“已验证 / 部分证据 / 缺失证据”。证据不足或全部检索结果无关时仍生成不含虚构引用的降级报告。
- 最终报告会接收已完成 `compare_papers`、`analyze_paper_evidence`、图谱分析等节点输出，仅用于 Agent 归纳和组织章节；事实主张仍须引用通过运行时验证的来源 ID。
- v0.5 新增知识图谱查询、方法比较、关系路径和研究空白工具。

## 11. 科研知识图谱架构

v0.5.0 在现有 SQLite 中建立异构知识图谱，不引入 Neo4j。

实体：

- Paper
- Author
- Topic
- Method
- Dataset
- Model
- Finding
- Institution

关系：

- CITES
- AUTHORED_BY
- STUDIES
- USES_METHOD
- USES_DATASET
- USES_MODEL
- SUPPORTS
- CONTRADICTS
- EXTENDS
- AFFILIATED_WITH

每条关系必须带：

- `paper_id`
- `page_number`
- `chunk_id`
- `evidence_text`
- `confidence`
- `extraction_method`

当前抽取采用可重复的词表、上下文、引用标记和句子线索规则。核心论文分析使用直接论文关系与共享科研实体投影的加权 PageRank。

研究空白与洞察接口还会从论文 Chunk 中提取作者明确写出的 Limitation 和 Future Work，按高相似表述归并，并保留论文、页码、Chunk 和原文。此类结果标记为 `paper_explicit`，与基于图谱覆盖、方法使用和冲突规则生成的 `deterministic_gap` 明确区分；系统自己的推断不会冒充作者明确结论。

真实主库验收结果：

- 本地论文：18 篇
- 页面：327 页
- Element：5,542 个
- Chunk：2,484 个
- 知识节点：66 个
- 证据关系：206 条
- 缺失溯源关系：0
- 核心论文：3 篇
- CitationEdge：0

知识图谱当前包含 10 个论文节点，尚未覆盖主库全部 18 篇论文；后续需要通过已有“重建知识图谱”流程补齐。由于当前真实库 CitationEdge 为 0，图谱主要依靠共享主题、方法、模型、作者和机构建立关联，不能宣称已形成完整引用网络。

## 12. 项目目录结构

```text
NetResearchAI/
├── backend/
│   ├── app/
│   │   ├── api/                  REST API
│   │   ├── core/                 统一响应与异常
│   │   ├── models/               SQLAlchemy 模型
│   │   ├── schemas/              Pydantic Schema
│   │   └── services/             检索、解析、综述、Agent、知识图谱服务
│   ├── data/                     运行时数据库、上传、模型与 Chroma
│   ├── scripts/                  维护与验收脚本
│   ├── tests/                    后端测试
│   └── requirements.txt
├── frontend/
│   ├── src/
│   │   ├── api/                  前端 API 客户端
│   │   ├── layouts/              应用布局
│   │   ├── router/               路由
│   │   ├── types/                TypeScript 类型
│   │   ├── utils/                图谱与任务工具
│   │   └── views/                科研工作台页面
│   ├── tests/                    前端与浏览器验收脚本
│   └── package.json
├── maintenance/                  报告与受控验收材料
├── submission/                   省赛提交材料
├── README.md
├── .env.example
├── start-backend.bat
├── start-frontend.bat
└── start.bat
```

## 13. 环境变量

完整说明见 `submission/2026_传智杯省赛/环境配置与部署说明.md`。

核心变量：

| 变量 | 默认值/说明 |
|---|---|
| `APP_NAME` | `NetResearch AI` |
| `APP_ENV` | `development` |
| `API_HOST` | `0.0.0.0` |
| `API_PORT` | `8000` |
| `DATABASE_URL` | 默认 `backend/data/netresearch.db` |
| `UPLOAD_DIR` | 默认 `backend/data/uploads` |
| `CHROMA_DIR` | 默认 `backend/data/chroma_db` |
| `MAX_UPLOAD_MB` | `50` |
| `MAX_BATCH_FILES` | `20` |
| `MAX_BATCH_UPLOAD_MB` | `200` |
| `OCR_ENABLED` | `true` |
| `OCR_LANGUAGE` | `eng+chi_sim` |
| `OCR_DPI` | `200` |
| `OCR_MIN_TEXT_CHARS` | `30` |
| `SEMANTIC_DUPLICATE_THRESHOLD` | `0.90` |
| `CORS_ORIGINS` | 本地前端地址列表 |
| `AGENT_MAX_CONCURRENT_RUNS` | `2` |
| `AGENT_LEASE_SECONDS` | `30` |
| `AGENT_HEARTBEAT_SECONDS` | `10` |
| `AGENT_POLL_SECONDS` | `1.0` |
| `LLM_API_KEY` | 必填时由参赛者本地配置，禁止提交 |
| `LLM_BASE_URL` | `https://api.deepseek.com/v1` |
| `LLM_MODEL_NAME` | `deepseek-chat` |

## 14. 安装与启动

### 快速启动

```bat
start.bat
```

### 分别启动

```bat
start-backend.bat
start-frontend.bat
```

后端：

```text
http://127.0.0.1:8000
http://127.0.0.1:8000/docs
```

前端：

```text
http://127.0.0.1:5173
```

### 手动安装

```bat
cd backend
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
python -m uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

```bat
cd frontend
npm install
npm run dev
```

## 15. 核心功能使用说明

### 论文导入

1. 打开“论文库”。
2. 上传单个 PDF 或选择多个 PDF 创建批量任务。
3. 查看解析、Chunk、索引和失败状态。
4. 解析完成后使用智能检索或知识问答。

### 证据问答

1. 打开“智能问答”。
2. 选择证据模式或通用知识模式。
3. 对论文内容提问。
4. 展开来源，核验论文、页码和 Chunk。

### 多文献综述

1. 打开“多文献综述”。
2. 选择 2～5 篇论文并填写研究问题。
3. 生成综述后查看证据覆盖、四维比较和 Future Work。
4. 点击引用跳转到论文对应页面。

### 每日推荐

1. 打开“每日论文推荐”。
2. 设置研究兴趣并保存。
3. 手动刷新当天 arXiv 推荐。
4. 查看推荐理由、已读、收藏和导入状态。

### Agent

1. 打开“自主科研 Agent”。
2. 输入研究目标并生成计划。
3. 检查节点、依赖、预算和工具。
4. 确认执行并查看节点轨迹、工具输入输出、证据和最终报告。

### 知识图谱

1. 打开“科研知识图谱”。
2. 点击“重建知识图谱”。
3. 按实体或关系筛选。
4. 点击节点查看逐边证据。
5. 查看核心论文、方法比较、关系路径和研究空白。

## 16. 数据持久化机制

- SQLite 是论文元数据、任务、引用、Agent 和知识图谱的主数据库。
- PDF 文件保存在配置的 `UPLOAD_DIR`。
- Chroma 保存在配置的 `CHROMA_DIR`。
- PDF、SQLite 与 Chroma 不承诺跨存储原子事务。
- 删除论文时先提交 SQLite 记录，再清理文件与向量；失败会保留可重试清理状态。
- Agent 使用租约、心跳和 Generation fencing 防止过期 Worker 写入。
- 索引通过内容哈希和稳定 Chunk ID 检测缺失、过期和孤立向量。
- 每日推荐和综述记录保存在 SQLite，刷新页面后可以恢复。

## 17. 测试与验收结果

### 自动化测试

- 后端全量回归记录：`566 passed`
- 前端工具测试记录：`55 passed`
- 前端类型检查与生产构建：通过，约 `2301 modules transformed`
- 知识图谱定向测试：`6 passed`

上述数字为已经执行并保存的验收记录，不等同于对所有外部依赖和全部历史测试的无限期保证。

### 真实主数据库验收

| 项目 | 结果 |
|---|---:|
| 本地论文 | 18 |
| 页面 | 327 |
| Chunk | 2,484 |
| 知识节点 | 66 |
| 知识关系 | 206 |
| 缺失证据关系 | 0 |
| 核心论文 | 3 |
| CitationEdge | 0 |

### 浏览器验收

- `/knowledge-graph` 成功加载 66 节点、206 关系。
- 实体筛选、节点详情、逐边证据、核心论文、方法比较、关系路径和研究空白均实际点击验证。
- 研究空白显示 14 项、32 条证据，其中 8 项为 `paper_explicit` 作者明确原文，6 项为系统规则提示；原文定位实际跳转到 `/papers/14?page=25`。
- 浏览器运行时错误为 0。

### 索引验收

- Demo Chroma 修复达到 474 Chunk / 474 Vector。
- Missing、Stale、Legacy、Orphan 均为 0。
- 正式数据库与 Chroma 文件在 v0.5 主库验收前后哈希不变。

## 18. API 概览

- `/api/health`
- `/api/papers/*`：论文、批量导入、检索、问答、版本、翻译
- `/api/citations/*`：引用图谱与重建
- `/api/reviews/*`：多文献综述会话
- `/api/discovery/*`：arXiv 搜索、收藏、追踪和每日推荐
- `/api/writing/*`：大纲、References、学术翻译
- `/api/datasets/analyze`：CSV 分析
- `/api/research-agent/*`：计划、Run、取消、恢复和报告
- `/api/knowledge-graph/*`：图谱、重建、节点、核心论文、方法比较、路径和空白

## 19. 当前功能边界

- 不宣称支持“整个互联网全部论文”的穷尽搜索。
- 外部 arXiv 摘要不作为本地全文或页码证据。
- 当前真实库 CitationEdge 为 0，图谱主要通过共享科研实体形成关联。
- 生成式大模型依赖外部 OpenAI-compatible API，不是本地 GPU LLM。
- 知识图谱使用规则抽取，尚未完成 LLM 实体消歧、时间演化和领域级完整关系覆盖。
- 完整学术写作编辑器、正文引用插入、修订历史和 DOCX/PDF 导出尚未实现。
- 服务端长期会话记忆、正式用户认证、多租户和完整云部署尚未实现。
- PDF 解析仍会将整篇 PDF 读入内存，尚无端到端有界内存保证。
- 单篇论文索引与删除仍依赖进程内协调，不建议当前版本启用多进程部署。
- Tesseract OCR 需要本机安装语言数据，复杂扫描件质量需要真实环境验收。
- 独立论文版本比较页面仍为 ComingSoon。

## 20. 后续规划

1. 增加正式数据库迁移、备份恢复和部署编排。
2. 完善引用解析和更大规模真实论文语料。
3. 增加知识图谱实体消歧、时间演化和外部学术实体。
4. 增加完整写作编辑器、引用插入和文档导出。
5. 增加认证、权限、多用户隔离和审计日志。
6. 建立持续集成、覆盖率、浏览器 E2E 和真实外部依赖 smoke test。

## 21. 安全与数据说明

- 不提交真实 `.env`、API Key、SQLite、Chroma、个人 PDF 文献或备份。
- `.env.example` 只提供变量名称和默认值。
- 外部大模型的请求由后端发出，前端不保存 API Key。
- 研究结果中的来源、页码和 Chunk 可由用户回到论文原文核验。
- 对预印本、摘要、全文、元数据和推断结论应保持来源区分。

## 22. 相关材料

省赛正式材料位于：

```text
submission/2026_传智杯省赛/
```

包括技术文档、部署说明、评审说明、功能清单、演示脚本、分镜、作品介绍和提交检查清单。
