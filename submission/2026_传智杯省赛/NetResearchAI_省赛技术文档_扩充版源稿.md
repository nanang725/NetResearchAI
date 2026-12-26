# NetResearch AI 省赛技术文档（扩充版）

**作品名称：NetResearch AI：证据优先的自主科研知识图谱工作台**

2026 第九届传智杯全国大学生数智创新与 AI 应用大赛  
AI 大模型创新应用挑战赛（个人赛）

版本：v0.5.0  
GitHub：<https://github.com/nanang725/NetResearchAI>

<!-- pagebreak -->

## 摘要

NetResearch AI 面向科研文献阅读、检索、比较和研究交付场景，构建一套证据优先的本地科研工作台。系统将 PDF 解析、BM25 与 BGE-M3 混合检索、RAG 问答、多文献综述、外部文献发现、自主科研 Agent 和跨论文知识图谱集成在同一套前后端架构中。

项目以“可追溯证据”为核心，不使用伪造论文或不可核验内容补足结果。论文问答、综述、Agent 报告和知识图谱关系尽量保留论文 ID、页码、Chunk 和原文证据。v0.4.0 建立了具有计划、预算、租约、恢复和 Generation fencing 的只读自主 Agent；v0.5.0 在 SQLite 上建立八类科研实体和十类关系，并提供 PageRank、方法比较、关系路径和研究空白探索。

当前主数据库只读验收包含 18 篇论文、327 页和 2,484 个 Chunk；知识图谱生成 66 个节点和 206 条带证据关系，其中论文节点 10 个，尚未覆盖全部本地论文。验收时 CitationEdge 为 0，因此本系统没有将当前图谱描述为完整引用网络。系统生成式回答依赖外部 OpenAI-compatible API，本地 BGE-M3 仅承担向量嵌入，不是本地 GPU 大语言模型。

本扩充版在原技术文档基础上增加应用场景、技术选型、模块调用关系、PDF 数据流水线、API 设计、前端页面、数据库关系和失败处理等内容。扩充部分仅使用当前源码、数据库验收结果、已有测试记录和真实页面截图，不增加未实现功能。

**关键词：** 科研助手；RAG；证据溯源；FastAPI；Vue 3；Research Agent；知识图谱；SQLite；Chroma

阅读说明：

- 第 1～5 章说明背景、需求和总体架构。
- 第 6～9 章说明 PDF、检索、综述和文献发现。
- 第 10～13 章说明 Agent、知识图谱、数据模型、API 和关键实现。
- 第 14～18 章说明测试、真实数据、部署、创新和局限。
- 所有数量均为当前真实验收记录，不把规划能力写成已实现结果。

真实性检查口径：

| 内容 | 依据 | 处理原则 |
|---|---|---|
| 功能描述 | 当前 `backend/`、`frontend/` 源码 | 未实现能力明确列入局限 |
| 数据规模 | v0.5 主库备份与验收报告 | 使用 10 篇、138 页、924 Chunk |
| 图谱指标 | 真实主库重建结果 | 使用 66 节点、206 关系、缺失溯源 0 |
| 浏览器结果 | 无头 Edge 实际操作报告 | 只描述实际点击和可见结果 |
| 测试结果 | 已执行测试与构建记录 | 注明测试范围，不扩大为永久保证 |
| 外部模型 | 配置的 OpenAI-compatible API | 不描述为本地 LLM |

<!-- pagebreak -->

## 1. 项目概述

### 1.1 项目定位

NetResearch AI 是一个单用户、本地优先的科研辅助工作台。其目标不是替代研究者，而是缩短从论文导入、证据检索、跨文献比较到研究任务执行和关系探索的流程。

### 1.2 核心原则

1. **Evidence-first**：结论和关系尽量绑定真实原文。
2. **来源区分**：本地全文、外部摘要、元数据和推断结论分别标识。
3. **可恢复执行**：长任务具有持久化状态、租约和失败恢复。
4. **本地数据优先**：论文、SQLite、Chroma 和 PDF 保存在本地。
5. **边界诚实**：未实现能力、真实覆盖不足和外部依赖明确披露。

### 1.3 当前版本

- 当前正式版本：v0.5.0
- v0.4.0：`8319cd1e5dee459b9299745886296910b28afdfd`
- v0.5.0：`1bb14e8a7ccdbc628a9a5313885aca5e5ab63d5d`

### 1.4 典型应用场景

**场景一：论文快速阅读与定位。** 用户导入一批 PDF 后，系统按页解析文本、表格和 References，生成可检索 Chunk。用户提出问题后，可以从回答跳回具体论文页面，而不是只在聊天窗口中阅读一段无来源文本。

**场景二：多论文方法比较。** 研究生或参赛者选择 2～5 篇论文，系统逐篇检索主题证据，比较方法、结果、结论与局限，并保留每篇论文的页码和 Chunk。综述结果同时记录任务状态，适合需要较长模型响应和多步检索的场景。

**场景三：研究任务自动编排。** 用户输入研究目标，Agent 先生成可编辑计划，再通过只读检索、比较、论文结构、References 和知识图谱工具执行。任务中的节点、工具调用和证据均可持久化和恢复。

**场景四：跨论文知识探索。** 用户从科研知识图谱查看作者、主题、方法、数据集、模型和 Finding 的关联，识别核心论文、共享方法、关系路径与研究覆盖不足。

### 1.5 建设目标与可验证结果

项目建设目标与实现证据对应如下：

| 目标 | 实现路径 | 可验证结果 |
|---|---|---|
| 降低无来源回答风险 | 页码/Chunk 证据与运行时校验 | 问答、综述和 Agent 均保留来源结构 |
| 避免单一检索偏差 | BM25 + BGE-M3 + RRF | 检索服务支持双通道与单通道降级 |
| 提高长任务可靠性 | SQLite Worker、Lease、Fencing | 导入和 Agent 回归覆盖恢复与并发 |
| 建立跨论文关系 | 科研知识图谱 | 真实主库 66 节点、206 条证据边 |
| 保持本地数据控制 | SQLite + 文件 + Chroma | 运行时数据不依赖云端数据库 |

## 2. 需求分析

### 2.1 目标用户

- 需要持续阅读和比较论文的个人研究者。
- 需要从大量 PDF 中定位页码证据的学生和教师。
- 需要自动规划检索、比较和报告任务的研究人员。
- 需要观察跨论文方法、数据集、模型和主题关系的科研团队。

### 2.2 功能需求

| 需求 | 目标 |
|---|---|
| 文献管理 | 安全上传、去重、解析、删除和版本登记 |
| 证据检索 | 关键词与语义检索融合，保留页码和 Chunk |
| 论文问答 | 基于全文证据回答，支持上下文和来源区分 |
| 多文献分析 | 比较 2～5 篇论文的方法、结果、结论和局限 |
| 外部发现 | 从 arXiv 获取真实题录、摘要、收藏和推荐 |
| 自主 Agent | 可编辑计划、只读工具、预算、恢复和报告 |
| 知识图谱 | 科研实体、证据关系、PageRank、路径和空白 |
| 数据持久化 | SQLite、Chroma 和文件存储可恢复、可审计 |

### 2.3 非功能需求

- 结果必须可回溯到真实论文来源。
- 外部服务失败不能伪装为成功。
- 任务重启后能够恢复或明确终止。
- 删除和索引操作应避免并发破坏。
- 本地开发环境可在 Windows 运行。
- 前端必须处理加载、空结果和错误状态。
- 材料与公开仓库不得包含 API Key、数据库或个人 PDF。

### 2.4 用户工作流

1. **导入阶段**：上传或批量导入 PDF，校验文件、计算哈希、创建解析任务。
2. **解析阶段**：按页提取文本和结构，生成 Element 与 Chunk，建立向量索引。
3. **检索阶段**：使用关键词或混合检索定位真实 Chunk。
4. **理解阶段**：使用证据问答或结构化阅读，返回来源并支持翻译。
5. **比较阶段**：选择 2～5 篇论文生成比较、综述和 Future Work。
6. **执行阶段**：Agent 根据计划调用只读工具生成可追溯报告。
7. **关联阶段**：知识图谱聚合科研实体和跨论文关系。
8. **维护阶段**：执行索引审计、引用重建、图谱重建和任务恢复。

### 2.5 范围与边界

当前系统的重点是多篇本地论文的研究工作流，不承担完整学术数据库、论文代写、同行评审结论判断或整个互联网论文的穷尽检索。系统没有认证和多租户能力，当前默认按单机、单用户方式运行。

## 3. 系统总体设计

系统采用前后端分离架构：

- 前端负责科研工作台、任务状态、图谱交互和证据展示。
- FastAPI 负责 API、参数校验、业务编排和统一错误响应。
- 业务服务负责 PDF、检索、LLM、综述、发现、Agent 和知识图谱。
- SQLite 保存结构化状态和任务数据。
- Chroma 保存 Chunk 向量。
- 文件系统保存 PDF。
- 外部 OpenAI-compatible API 提供生成式模型能力。

![项目总体架构](assets/project-architecture.png)

### 3.1 分层与调用关系

系统使用显式分层，而不是让页面直接访问数据库或外部模型：

- 表现层负责用户操作、状态展示、图表和证据跳转。
- 接口层负责 URL、HTTP 方法、参数校验和统一响应。
- 业务层组合检索、解析、LLM、Worker 和持久化服务。
- 基础设施层负责数据库会话、导入 Worker、Agent Dispatcher 和 operation coordination。
- 数据与外部服务层包含 SQLite、PDF 文件、Chroma、BGE-M3、外部 LLM 和 arXiv。

![前后端分层与模块调用](assets/layered-architecture.png)

前端只调用 `/api`，开发时由 Vite 代理到 FastAPI。FastAPI 通过 `Depends(get_db)` 创建独立数据库 Session，业务服务在一次请求内完成读取、状态更新或任务入队。外部 LLM 和 arXiv 调用只能在后端服务中发生，API Key 不进入前端。

### 3.2 本地部署拓扑

当前正式验收采用本地部署：

- 后端监听 `127.0.0.1:8000`。
- 前端 Vite 监听 `127.0.0.1:5173`。
- SQLite、PDF、Chroma 位于 `backend/data` 下的配置目录。
- PDF 和 Chroma 文件不通过浏览器直接访问。
- LLM 请求由后端发往外部 OpenAI-compatible API。

该拓扑便于个人比赛演示和本地数据控制，但不是高可用生产集群。

## 4. 系统技术架构

### 4.1 前端

Vue 3 与 TypeScript 构建单页应用，Vue Router 管理论文库、阅读器、问答、检索、知识图谱、综述、写作、推荐和 Agent 页面。Element Plus 提供交互组件，ECharts 绘制引用图和知识图谱。

### 4.2 后端

FastAPI 提供 REST API；Pydantic 负责请求和输出验证；SQLAlchemy 管理 SQLite；后台线程处理批量导入和 Agent Dispatcher。统一响应结构包含 `success`、`data` 和 `error`。

### 4.3 外部依赖

- OpenAI-compatible 生成式 LLM。
- 本地 BGE-M3 embedding 模型。
- ChromaDB 向量数据库。
- arXiv 官方 Atom API。
- 可选 Tesseract OCR。

### 4.4 技术选型依据

| 技术 | 选择理由 | 当前职责 | 主要边界 |
|---|---|---|---|
| Vue 3 + TypeScript | 组件化、类型检查和科研工作台交互 | 页面、路由、图表、任务状态 | 无服务端渲染，不是多租户前端 |
| FastAPI | 类型友好的 API、依赖注入和 OpenAPI | REST、校验、统一响应 | 不是完整任务调度平台 |
| SQLite | 单机部署简单、事务和查询足够 | 元数据、任务、证据、图谱 | 多进程写入和迁移能力有限 |
| Chroma | 与 Sentence Transformers 易集成 | Chunk 向量持久化与检索 | 与 SQLite 无分布式事务 |
| PyMuPDF | 可按页提取文本、结构和坐标 | PDF/Element/References | 仍需整篇加载，复杂版面需规则 |
| BGE-M3 | 本地语义向量能力 | 1024 维文本嵌入 | 不是生成式 LLM |
| OpenAI-compatible API | 与现有 SDK 兼容，可替换供应商 | 问答、综述、翻译和规划 | 依赖网络、额度和模型质量 |

### 4.5 模块职责边界

`paper_service.py` 负责论文资源生命周期；`ingestion_service.py` 负责批量任务和 Worker；`retrieval_service.py` 负责 BM25/向量/RRF；`llm_service.py` 负责外部模型客户端；`literature_review_service.py` 负责多论文证据比较；`research_agent/*` 负责计划、执行和恢复；`knowledge_graph_service.py` 负责图谱查询和分析。路由层不复制业务算法，前端不重新计算服务端证据归属。

## 5. 核心功能模块设计

| 模块 | 核心服务 | 主要输出 |
|---|---|---|
| 论文管理 | `paper_service.py` | 元数据、页面、Element、Chunk |
| PDF 解析 | `pdf_service.py` | 结构化页面与 References |
| 检索 | `retrieval_service.py` | BM25/向量/RRF 结果 |
| 问答 | `agent_service.py`、`llm_service.py` | 带来源回答 |
| 综述 | `literature_review_service.py` | 四维比较与 Future Work |
| 文献发现 | `discovery_service.py`、`arxiv_service.py` | 外部题录、收藏、追踪 |
| Agent | `research_agent/*` | 计划、工具轨迹、证据、报告 |
| 知识图谱 | `knowledge_graph_service.py` | 实体、关系、分析结果 |

### 5.1 前端核心页面

| 路由 | 页面 | 真实数据与交互 |
|---|---|---|
| `/` | 科研工作台 | 论文统计、最近任务、功能入口与检索 |
| `/library` | 论文库 | 上传、批量任务、状态、索引审计、版本操作 |
| `/papers/:id` | 论文阅读器 | 页面、Element、References、翻译和证据定位 |
| `/search` | 智能检索 | BM25/BGE-M3 混合检索结果 |
| `/qa` | 智能问答 | 论文证据/通用知识模式、上下文和来源展开 |
| `/discovery` | 每日论文推荐 | 研究兴趣、arXiv 批次、搜索、收藏、追踪 |
| `/review` | 多文献综述 | 2～5 篇论文、任务恢复、比较和 Future Work |
| `/writing` | 学术写作 | 大纲、References、学术翻译、CSV 分析 |
| `/graph` | 引用图谱 | 本地引用关系与 PageRank |
| `/knowledge-graph` | 科研知识图谱 | 实体/关系筛选、节点证据、核心论文和空白 |
| `/research-agent` | 自主科研 Agent | 计划编辑、执行轨迹、证据和报告 |

### 5.2 前后端接口协作

页面不直接读取 SQLite 或 Chroma。以前端检索为例，页面将查询参数交给 Axios，Vite 代理到 FastAPI，路由校验参数后调用 `search_chunks_hybrid()`，服务组合 SQLite/Chroma 结果并返回统一 JSON。前端只负责展示、分页、加载和错误状态。对于长任务，API 返回任务或 Run 标识，前端根据状态轮询，而不是在单次 HTTP 请求中等待全部执行。

![典型 API 请求与依赖关系](assets/api-call-flow.png)

### 5.3 请求生命周期与状态处理

一次普通请求的生命周期如下：

1. 前端 Axios 添加 `/api` 路径和 JSON 参数。
2. Vite 开发代理或生产反向代理将请求转发给 FastAPI。
3. FastAPI 将 Path/Query/Body 映射到 Pydantic 模型并执行范围校验。
4. 依赖注入创建业务 Session，路由调用对应 Service。
5. Service 读取 SQLite、Chroma、PDF 或外部 API，并保持来源类型。
6. 统一响应层返回 `success/data/error`；失败包含稳定错误 code。
7. 前端更新加载、数据、空状态或错误状态；长任务根据 ID 轮询。

| 状态 | 典型场景 | 前端行为 |
|---|---|---|
| 200/201 | 查询成功、资源创建 | 展示数据和来源 |
| 202 | 综述、Agent 或批量任务已入队 | 保存任务 ID 并轮询 |
| 404 | 论文、节点或任务不存在 | 显示明确空/错误提示 |
| 409 | 重复上传、状态冲突或条件未满足 | 引导用户查看现有记录或重试 |
| 422 | 参数、范围或 Schema 校验失败 | 展示可修正的校验信息 |
| 502/504 | 外部模型或 arXiv 不可用 | 保留错误，不生成伪结果 |

请求层的职责是“校验、编排和返回事实”，不在路由中重新计算证据归属，也不把外部失败转换为成功。

<!-- pagebreak -->

## 6. PDF 解析与 OCR

PDF 首先执行文件头和加密校验，再通过 PyMuPDF 按页提取文本。解析结果分为：

- Paper：论文元数据。
- PaperPage：页码、页面文本和解析状态。
- PaperElement：段落、表格、公式文本、图像、图注和 References。
- PaperChunk：用于检索和证据定位的内容块。

页级检查点记录 pending、processing、completed 和 failed。失败页可单独重试，已完成页不会重复插入。扫描页在缺少可提取文本时可调用 Tesseract OCR；OCR 失败会记录错误，不生成虚假文本。

当前限制是解析阶段仍将整篇 PDF 读入内存，尚未达到端到端有界内存保证。

### 6.1 导入与解析流水线

![PDF 导入与索引流水线](assets/pdf-ingestion-pipeline.png)

1. 上传接口检查扩展名、PDF 文件头、文件大小和空文件。
2. 读取文件内容计算 SHA-256，与已有 Paper 比较以拦截精确重复。
3. 加密 PDF 在解析前拒绝；批量文件分别入队，单个失败不阻断其他文件。
4. PyMuPDF 按页提取文本、布局和元素，保存页码与元素顺序。
5. 对文本不足的扫描页，在 OCR 开关允许时调用 Tesseract；失败写入 `ocr_error`。
6. 结构化元素转为检索 Chunk，保留 page、element、content type 和稳定顺序。
7. 完整页面状态完成后才允许索引，失败页可从中断位置重试。
8. 索引使用稳定 Chunk ID 写入 Chroma，并在 metadata 中保存内容哈希和 schema。

### 6.2 页面检查点与失败恢复

`PaperPage` 保存 `pending`、`processing`、`completed`、`failed` 等状态以及 checkpoint generation、worker 和 section context。重试仅处理未完成或失败页，已完成页不会重复写入 Element/Chunk。Generation fencing 防止旧 Worker 在页面被新 Worker 接管后提交过期结果。

### 6.3 分块与索引持久化

Chunk 顺序由全局 chunk index 和页内 page chunk index 共同确定。索引前检查论文解析完整性；索引审计将结果划分为一致、缺失、过期、历史旧 schema、孤立和无法验证。只删除 SQLite 中确认不存在的孤立向量，避免因一次读取错误破坏有效索引。

## 7. RAG 与证据溯源

### 7.1 混合检索

BM25 提供关键词精确匹配，BGE-M3 提供本地语义向量检索，RRF 融合两个排序结果。查询可以限定全库或指定论文范围。

![RAG 证据链](assets/rag-flow.png)

### 7.2 证据回答

证据模式先检索和过滤相关 Chunk，再把带有编号的证据交给 LLM。回答包含来源标签；无有效证据时不应生成论文结论。通用知识模式不会使用论文证据，并应与论文证据模式明确区分。

### 7.3 上下文

最近最多 12 条对话历史用于理解追问。服务端不保存长期会话记忆，当前上下文不是生产级长期科研记忆。

### 7.4 检索通道与降级

BM25 擅长术语、编号和精确词；BGE-M3 更适合语义改写。两个通道成功时通过 RRF 融合；一个通道失败时保留另一个通道结果，并在日志或接口状态中保留失败事实。两个通道都失败时返回空结果，不生成伪造证据。

### 7.5 证据层级

| 来源类型 | 允许用途 | 不允许用途 |
|---|---|---|
| 本地页面/Chunk | 证据回答、综述、Agent 报告 | 脱离原文扩展为事实 |
| 外部 arXiv 摘要 | 候选论文和摘要证据 | 冒充本地全文或伪造页码 |
| 元数据 | 题录、来源、链接和去重 | 冒充论文结论 |
| 模型推断 | 明确标注的推断 | 伪装为作者原文 |

### 7.6 证据定位

检索返回论文 ID、页码、Chunk ID 和文本。综述服务进一步验证 Chunk 是否属于所选论文；Agent 在运行时重新读取本地 Chunk 并校验内容哈希和 ownership。前端跳转链接使用 `paper_id + page_number`，用户可回到阅读器核验。

## 8. 多论文分析与综述

多文献综述接收 2～5 篇本地论文和研究主题。系统逐篇检索证据，生成章节、方法/结果/结论/局限四维比较、证据覆盖和 Future Work。

关键约束：

- 引用必须对应所选论文的真实 Chunk。
- 不允许跨论文错配证据归属。
- 证据不足维度明确标记。
- Future Work 区分作者明确表述和基于局限的推断。
- 综述记录持久化到 SQLite，刷新后可恢复。

### 8.1 综述任务状态

综述会话先写入 `literature_review_records`，再进入 `queued -> running -> completed/failed`。原始配置、结果 JSON、错误、开始与完成时间均保存。重复请求如果配置相同且仍处于活动状态，可以复用会话；失败后支持重试。服务重启时，未完成的记录会转为明确的可重试失败状态，而不是永远显示运行中。

### 8.2 证据绑定规则

服务端验证每个 citation ID、论文 ownership、比较维度和 claim kind。若模型返回的证据不属于对应论文，任务失败或要求修复，不把错误引用写入最终结果。未来工作分为作者明确表述与基于限制的推断。

## 9. 文献发现与每日推荐

arXiv 服务通过官方 Atom API 获取题录和摘要，限制请求频率、超时和结果数量。文献发现支持：

- 外部搜索、分页和排序。
- 收藏前官方元数据复核。
- 真实 PDF 下载与现有 ImportJob 复用。
- SHA 去重、解析和索引。
- 关键词手动追踪。
- 每日兴趣批次、推荐理由和已读状态。

推荐理由由关键词覆盖、标题命中和提交时间等确定性规则生成，不是对论文实验结论的判断。外部摘要不能冒充本地全文或带页码引用。

### 9.1 每日推荐持久化

研究兴趣保存在 `discovery_interest_profiles`；每日运行保存 `daily_recommendation_batches` 和 `daily_recommendation_items`。推荐项记录外部论文、匹配兴趣、分数、规则理由、已读和位置。页面刷新通过 GET 读取当天批次，不因重新打开页面而重复生成。

### 9.2 收藏与导入状态

收藏保存外部论文引用，绑定 ImportJob/Item 后可显示 queued、running、imported 或 failed。PDF 下载失败不会删除收藏记录；成功导入复用精确哈希去重。系统只处理真实元数据和真实可下载 PDF，不以伪造论文数量补足推荐结果。

<!-- pagebreak -->

## 10. Agent 架构与工具调用

### 10.1 生命周期

Agent 采用持久化状态机：

`目标 -> Planner 草稿 -> 用户编辑/确认 -> DAG 节点 -> Worker 领取 -> ToolRegistry -> 证据校验 -> 重规划/完成 -> 报告`

![Agent 执行与恢复流程](assets/agent-flow.png)

### 10.2 可靠性机制

- SQLite 原子租约，同一 Run 同时只有一个有效 Worker。
- Heartbeat 定期续租。
- 租约过期后允许接管，Generation 自增。
- 旧 Generation 的节点、工具调用和 Artifact 提交被 fencing 拒绝。
- 成功节点输出可以复用，中断工具调用保留历史。
- 支持协作取消、超时、预算和失败策略。

### 10.3 工具与证据

工具为只读白名单，参数和输出均由 Pydantic Schema 校验。工具包括本地混合检索、arXiv 搜索、多论文比较、大纲、References、论文结构、引用图、知识图谱和分析工具。

本地证据要求真实 paper/page/chunk，运行时重新校验证据归属和内容哈希。外部 arXiv 只允许摘要来源，不允许伪造页码。

### 10.4 预算

默认最多 4 次 LLM 调用，最终报告至少预留 1 次。工具、模型、arXiv 请求和总时长均在计划校验和执行期间受限。

### 10.5 Run 状态与节点状态

| 对象 | 常见状态 | 说明 |
|---|---|---|
| Run | pending/running/completed/partial/completed_with_warnings/failed/cancelled | 顶层研究任务 |
| Node | pending/running/completed/failed/skipped/blocked | DAG 节点 |
| ToolCall | running/succeeded/failed/timeout | 单次工具审计 |
| Evidence | valid/invalid | 来源运行时验证结果 |
| Artifact | plan/report/strategy/recovery | 可审计交付物 |

Run 的 `draft` 状态不会由恢复 Worker 自动执行，必须经用户确认。租约和 generation 写入 Run；节点与工具提交在事务中检查 generation，旧执行不能覆盖新执行。

### 10.6 工具分类

| 类别 | 工具示例 | 是否为只读 |
|---|---|---|
| 本地证据 | `inspect_local_library`、`search_local_papers`、`get_paper_structure` | 是 |
| 外部来源 | `search_arxiv` | 是 |
| 证据综合 | `compare_papers`、`generate_research_outline`、`get_verifiable_references` | 是 |
| 引用与图谱 | `get_citation_graph`、`explore_knowledge_graph`、`compare_knowledge_methods`、`find_knowledge_path`、`explore_research_gaps` | 是 |

工具输入和输出均由 Pydantic Schema 校验，未知工具、非法参数、非法绑定和输出结构错误会被分类记录。

### 10.7 失败与恢复

- 工具超时：按 retry limit 决定重试或失败。
- 非关键节点失败：可 skip，依赖节点被阻塞并进入警告或部分完成。
- 绑定为空：不调用下游工具，记录结构化错误。
- 租约丢失：停止提交，由新 Worker 接管。
- 服务重启：恢复 pending 或过期 running Run，复用有效已完成节点。
- 最终报告无有效来源：不能把 Run 标记为 completed。
- 最终报告接收已完成 `compare_papers`、`analyze_paper_evidence` 等节点的精简分析摘要，仅用于归类和组织章节；这些摘要不算新证据，事实主张仍须引用通过校验的 S 来源。

## 11. 科研知识图谱

### 11.1 模型

节点类型：Paper、Author、Topic、Method、Dataset、Model、Finding、Institution。

关系类型：CITES、AUTHORED_BY、STUDIES、USES_METHOD、USES_DATASET、USES_MODEL、SUPPORTS、CONTRADICTS、EXTENDS、AFFILIATED_WITH。

### 11.1.1 节点语义

| 节点 | 表示内容 | 典型关系 |
|---|---|---|
| Paper | 本地论文及其去重主记录 | CITES、SUPPORTS、CONTRADICTS、EXTENDS |
| Author | 论文作者 | AUTHORED_BY、AFFILIATED_WITH |
| Topic | 研究问题或主题 | STUDIES |
| Method/Dataset/Model | 方法、数据和模型实体 | USES_METHOD/USES_DATASET/USES_MODEL |
| Finding | 带结果线索的论文句子 | Paper SUPPORTS Finding |
| Institution | 机构或院系 | AFFILIATED_WITH |

![知识图谱数据链](assets/kg-flow.png)

### 11.2 证据边

每条关系必须包含：

- `paper_id`
- `page_number`
- `chunk_id`
- `evidence_text`
- `confidence`
- `extraction_method`

数据库层对页码、证据文本和置信度设置约束，无法定位 Chunk 的候选不写入图谱。

### 11.3 抽取

- 作者来自论文元数据并要求在 Chunk 中找到。
- 主题、方法、数据集、模型和机构使用词表与上下文规则。
- Finding 来自带结果线索的完整句子。
- CITES 复用可靠引用边并回查同页 Chunk。
- SUPPORTS、CONTRADICTS、EXTENDS 需要引用标记和语义线索。

### 11.4 分析

- 直接关系与共享实体投影的加权 PageRank。
- 核心论文识别。
- 2～5 篇论文的 USES_METHOD 比较。
- 无向最短关系路径。
- 主题覆盖、方法缺少跨论文比较和冲突线索。

### 11.4.1 关系抽取和证据置信度

规则抽取将词表命中、上下文模式、作者元数据、引用边和语义线索分开记录。CITES 的置信度来自引用匹配；AUTHORED_BY 需要作者文本和 Chunk 共现；Finding 需要句子中的结果线索；SUPPORTS/CONTRADICTS/EXTENDS 需要同句引用标记与语义线索。置信度不是论文真实性概率，只用于抽取可信度排序。

### 11.4.2 路径和研究空白

关系路径以论文节点为端点进行无向 BFS，返回节点序列、每条边的方向、论文、页码、Chunk 和证据。研究空白包含单论文主题、有限主题覆盖、多论文使用同一方法但缺少跨论文比较关系，以及明确冲突线索。结果只是当前本地图谱的覆盖提示，不是对整个领域的结论。

研究空白接口同时扫描论文正文中的明确学术表述：只有出现 `Limitations of this study`、`Future work will/should`、`we plan to` 等作者责任明确的完整句子才进入作者原文洞察；近似表述按词项相似度归并到同一线索，并保留每篇论文、页码、Chunk 和原文。响应以 `origin=paper_explicit` 标记作者明确内容，与由图谱覆盖规则生成的系统提示区分，不从缺失证据自动推导作者没有说过的问题。

### 11.5 真实页面

![知识图谱总览](assets/knowledge-graph-initial.png)

浏览器验收中，知识图谱页面实际加载 66 个节点和 206 条关系。搜索 `NANOGPT` 后显示 20 个节点、102 条关系，说明搜索条件过滤有效。页面统计区明确显示缺失溯源关系为 0，但 CitationEdge 现状仍为 0，真实库的主要关联来自共享实体。

总览页按四层组织信息：

| 区域 | 内容 | 交互结果 |
|---|---|---|
| 顶部筛选 | 实体搜索、节点类型、关系类型 | 重新请求 `/knowledge-graph` |
| 统计卡 | 节点、关系、证据完整、论文、核心论文、缺失溯源 | 快速判断图谱规模与质量 |
| 交互图 | ECharts 力导向图、节点颜色、连线箭头 | 缩放、拖拽、点击节点 |
| 详情区 | 快速节点、实体类型、关系方向、来源证据 | 读取 `/entities/{id}` 并跳转论文 |

![知识图谱节点证据](assets/knowledge-graph-node-detail.png)

节点详情实际显示 NANOGPT 的 97 条关系、PageRank 和核心论文标记。首条 `AUTHORED_BY` 关系包含第 1 页、Chunk 475 和作者原文。右侧详情面板提供快速节点、实体类型、关系方向、证据置信度和“查看原文”入口。

节点详情读取流程如下：

1. 用户在图中点击节点或在选择器选择节点。
2. 前端调用 `GET /api/knowledge-graph/entities/{node_id}`。
3. 后端读取节点、全部入边/出边和邻居节点。
4. 后端为详情返回全局 PageRank、度数和适用的核心论文指标。
5. 前端渲染关系类型、方向、论文标题、页码、Chunk 和证据文本。
6. 用户点击“查看原文”时，以 `paper_id + page_number` 跳转阅读器。

如果节点不存在，API 返回明确的 404；如果关系缺少 Chunk，抽取阶段不会生成该关系。该流程保证页面展示和数据库证据约束一致。

图谱接口的核心数据契约如下：

| 对象 | 关键字段 | 前端用途 |
|---|---|---|
| Node | `id`、`node_type`、`label`、`paper_id`、`degree`、`pagerank` | 节点颜色、大小、详情和核心论文标记 |
| Edge | `source`、`target`、`relation_type`、`paper_id`、`page_number`、`chunk_id` | 连线、关系筛选和来源定位 |
| Evidence | `evidence_text`、`confidence`、`extraction_method` | 详情面板和原文核验 |
| Stats | 节点/关系计数、证据完整计数、核心论文数、缺失溯源数 | 顶部统计和质量检查 |

前端不自行推断关系或 PageRank。排序、核心论文、路径和研究空白均由后端基于 SQLite 图谱计算；浏览器只完成可视化映射。这样可避免不同页面显示不一致的图谱指标。

![知识图谱研究空白](assets/knowledge-graph-analysis.png)

研究空白页面实际显示 14 项提示、32 条证据，其中 6 项为方法缺少跨论文比较、主题覆盖有限和单论文主题等系统规则提示，8 项为带真实页码与 Chunk 的作者明确局限或未来方向。系统没有据此判断某一研究一定无人做，只表达当前本地论文中的覆盖和原文表述。

| 空白类型 | 判定条件 | 解释边界 |
|---|---|---|
| 单论文主题 | 主题仅由一篇论文提供证据 | 说明本地覆盖窄，不代表领域空白 |
| 有限主题覆盖 | 主题由两篇本地论文覆盖 | 仍需扩大语料确认 |
| 方法缺少跨论文比较 | 多篇论文使用同一方法，但无语义比较边 | 提示比较机会，不判断方法优劣 |
| 未解决冲突 | 存在带证据的 CONTRADICTS 关系 | 不自动裁定哪篇论文正确 |

这些规则全部基于当前 SQLite 图谱和证据边，不调用 LLM 生成空白结论。该设计使评审可以沿着每条提示回到原文。

研究空白结果至少保留 `gap_type`、标题、说明、相关论文 ID 和证据列表。每条证据仍包含论文、页码、Chunk 和文本；用户可点击“查看原文”回到阅读器。当前页面显示 14 项空白和 32 条证据，说明分析并非只返回一句概括，而是提供可继续核验的线索。

图谱分析的浏览器与 Agent 工具验收可以使用同一批真实数据复核：

| 分析 | 实际输入 | 实际输出 |
|---|---|---|
| 方法比较 | 论文 5、9 | 3 个方法实体、17 条来源 |
| 关系路径 | 论文 3 → 8 | 3 个节点、2 条边、2 条证据 |
| 研究空白 | 全库 | 14 项空白、32 条证据 |
| 图谱探索 | 论文 5 | 13 个结果、20 条来源 |

方法比较展示方法被哪些论文使用，不自动判断“最佳方法”；关系路径表示当前证据图中的可达链，不代表因果关系；研究空白表示当前语料覆盖不足。三类分析都受本地论文规模、抽取规则和 CitationEdge 现状限制，文档与页面均保持这一解释边界。

## 12. 数据库和持久化设计

![SQLite 核心数据模型](assets/data-model.png)

### 12.1 SQLite

主要数据域：

- 论文、页面、Element、Chunk。
- 导入 Job/Item。
- 引用 Reference/Edge。
- Agent Run/Node/ToolCall/Evidence/Artifact。
- 知识图谱 Node/Edge/ExtractionRun。
- 外部论文、收藏、追踪和每日推荐。
- 多文献综述记录。

SQLite 启用外键。启动时使用 SQLAlchemy `create_all` 和兼容式增量 Schema 修补。当前没有 Alembic/Flyway。

### 12.2 Chroma

Chunk 使用稳定 ID 写入 Chroma。Metadata 包含内容哈希、论文信息、页码和索引 schema。索引审计可区分缺失、过期、旧 schema、孤立和无法验证。

### 12.3 一致性与恢复

SQLite 与 Chroma 不具备分布式事务。系统通过导入任务、lease fencing、内容哈希、索引审计和定向重建降低不一致风险。

### 12.4 关键表关系

| 主表 | 子表/关联 | 关系说明 |
|---|---|---|
| Paper | PaperPage | 一篇论文对应多页 |
| PaperPage | PaperElement | 页面包含段落、表格、公式、图像、References |
| PaperElement | PaperChunk/ CitationReference | 元素可关联 Chunk，References 元素产生引用记录 |
| Paper | PaperVersion | 论文可显式登记一个版本组 |
| PaperImportJob | PaperImportItem | 批量任务拆分文件项，项保留解析和索引状态 |
| CitationReference | CitationEdge | 可靠匹配的引用记录最多对应一条本地边 |
| ResearchAgentRun | Node/ToolCall/Evidence/Artifact | Run 的全过程审计 |
| KnowledgeNode | KnowledgeEdge | 实体关系边和证据 |
| ExternalPaper | Favorite/TrackingRunItem/DailyRecommendationItem | 外部题录、收藏、追踪和推荐 |
| LiteratureReviewRecord | JSON 结果 | 综述任务和结果 |

### 12.5 API 设计原则

- API 前缀统一为 `/api`。
- 成功响应统一为 `success/data/error`，错误包含稳定 code。
- 请求参数尽可能由 Pydantic 和 FastAPI Query 约束。
- 长任务返回任务 ID 或 Run ID，由前端轮询状态。
- 本地文件、密钥和向量目录不暴露给前端。
- 禁止伪成功：任务失败、外部服务错误和证据不足保留明确状态。

### 12.6 核心 API 组

| API 组 | 主要接口 | 用途 |
|---|---|---|
| 健康检查 | `GET /health` | 版本、运行状态与能力标志 |
| 论文 | `GET /papers`、`GET /papers/{id}`、`POST /papers/upload` | 论文列表、详情、上传 |
| 批量任务 | `/papers/import-jobs` | 批量导入、进度、重试 |
| 索引维护 | `/papers/index/consistency`、`/papers/index/rebuild` | 索引审计和定向修复 |
| 检索问答 | `/papers/search`、`/papers/agent/chat` | 混合检索与证据问答 |
| 引用 | `/citations/graph`、`/citations/papers/{id}`、`/citations/rebuild` | 引用边、PageRank 和重建 |
| 综述 | `/reviews`、`/reviews/sessions` | 同步综述和持久化任务 |
| 文献发现 | `/discovery/search`、`/favorites`、`/daily`、`/tracking` | arXiv 搜索和推荐 |
| 写作与数据 | `/writing/outline`、`/references`、`/datasets/analyze` | 证据大纲、References、CSV |
| Agent | `/research-agent/plans`、`/runs`、`/report` | 计划、执行、恢复和报告 |
| 知识图谱 | `/knowledge-graph`、`/entities/{id}`、`/path`、`/research-gaps` | 图谱查询和分析 |

### 12.7 关键调用流程

**论文导入**：`/upload` 或 ImportJob -> 文件校验 -> SHA 去重 -> 解析/索引 Worker -> SQLite + Chroma。

**证据问答**：前端问题 -> `/papers/agent/chat` -> 意图与范围 -> BM25/BGE-M3 -> RRF -> 相关过滤 -> 外部 LLM -> 来源响应。

**Agent 执行**：计划草稿 -> 用户编辑/确认 -> Run 持久化 -> Worker 领取 -> ToolRegistry -> 证据验证 -> 节点输出 -> 最终报告。

**知识图谱分析**：SQLite 论文/Chunk/引用 -> 规则抽取 -> KnowledgeEdge -> PageRank/路径/空白 -> 前端图谱和 Agent 工具。

## 13. 核心技术实现

### 13.1 稳定 Chunk 与页码

页面顺序和页内顺序持久化，重试时保持稳定。向量 ID 和原文 Chunk 可相互映射。

### 13.2 导入任务

批量任务使用 SQLite 条件更新领取，通过 lease、heartbeat 和 generation 防止多 Worker 覆盖。

### 13.3 引用匹配

References 通过 DOI、arXiv ID、规范化标题、作者和年份匹配本地论文。未匹配和歧义记录保留，不强行制造边。

### 13.4 Agent 证据验证

证据在运行时回查论文、页码、Chunk、内容哈希和 ownership；非法来源不能进入最终报告。

### 13.5 知识图谱 PageRank

当直接论文关系不足时，根据多个论文共享同一科研实体建立低权重投影边。该方法用于本地语料中的相对核心性，不代表学术领域权威排名。

### 13.6 任务幂等与内容一致性

向量 ID 使用稳定映射，未变化内容的 Chunk 可跳过重复写入；内容、标题、页码或 schema 变化会使索引标记为 stale。导入重试跳过已完成页面；Agent 恢复复用仍有效的节点输出。外部服务和数据库不是同一事务，系统通过状态、哈希、重试和审计降低不一致。

### 13.7 安全边界

项目不允许 Agent 执行写文件、删除或任意网络工具；工具白名单全部为只读。API Key 只从后端 Settings 读取。材料生成不读取或打包真实 `.env`、SQLite、Chroma 或用户 PDF。

## 14. 系统测试

### 14.1 自动化测试

验收记录：

- 后端全量回归：566 passed。
- 前端工具测试：55 passed。
- 前端类型检查和生产构建：通过，约 2301 modules transformed。
- 知识图谱定向测试：6 passed。

测试覆盖：

- PDF、页面、表格、References 和 OCR 状态。
- BM25、向量检索、RRF 和失败降级。
- 导入 Job 状态、lease 和 fencing。
- 索引一致性、孤立向量和定向修复。
- 多文献综述、证据归属、Future Work 和失败恢复。
- Agent 计划、预算、恢复、取消、证据和报告。
- 知识图谱抽取、路径、方法比较、空白和 Agent 工具。

### 14.2 测试边界

部分 arXiv、LLM 和 OCR 测试使用 Mock。Mock 测试证明业务规则和错误处理，不等同于外部服务永久可用。真实 LLM 质量仍需要额外人工验收。

### 14.3 测试分层

| 测试层 | 覆盖内容 | 证据形式 |
|---|---|---|
| 单元/服务 | 检索、引用、PageRank、状态机、证据验证 | pytest |
| API | 请求契约、错误码、分页、任务和报告 | TestClient |
| 数据库迁移 | 增量字段、幂等、恢复和 generation | SQLite 测试 |
| 前端工具 | 图谱映射、计划编辑、任务轮询、翻译 | Node test |
| 浏览器验收 | 图谱加载、筛选、节点证据、路径和空白 | 无头 Edge + JSON/截图 |
| 真实数据验收 | 10 篇论文、924 Chunk、66 节点、206 关系 | 主库副本与浏览器报告 |

### 14.4 实际执行范围

后端全量回归记录为 566 passed；前端记录为 55 passed；生产构建约 2301 modules transformed；知识图谱定向测试为 6 passed。上述数字不是所有历史测试的永久证明，也不代表外部 LLM、真实 OCR 和 arXiv 的所有运行时边界均已覆盖。

## 15. 真实数据验收

### 15.1 主数据库

| 指标 | 结果 |
|---|---:|
| 本地论文 | 18 |
| 页面 | 327 |
| Element | 1,084 |
| Chunk | 2,484 |
| CitationReference | 431 |
| CitationEdge | 0 |

知识图谱重建：

| 指标 | 结果 |
|---|---:|
| 节点 | 66 |
| 关系 | 206 |
| 证据完整关系 | 206 |
| 缺失溯源关系 | 0 |
| 核心论文 | 3 |
| 跳过的空 Chunk | 0 |

节点分布：

| 类型 | 数量 |
|---|---:|
| Paper | 10 |
| Author | 20 |
| Institution | 9 |
| Topic | 5 |
| Method | 6 |
| Dataset | 3 |
| Model | 4 |
| Finding | 9 |

### 15.2 数据安全

- 主库重建前后论文、页面、Element、Chunk、ImportJob、Citation 数量一致。
- PDF 清单和 SHA-256 一致。
- Chroma 文件清单和 SHA-256 一致。
- `.env` 未修改。
- 主库变化仅来自新增知识图谱表和关系数据。

### 15.3 浏览器验收

- `/knowledge-graph` 加载 66 节点、206 关系。
- 搜索 `NANOGPT` 后筛选为 20 节点、102 关系。
- NANOGPT 节点显示 97 条关系。
- 核心论文 3 篇。
- 方法比较显示 2 个方法实体。
- 关系路径显示两跳路径和 2 条证据。
- 研究空白显示 14 项、32 条证据。
- 浏览器运行时错误 0。

### 15.4 Agent 工具验收

- 图谱探索：13 个结果、20 条来源。
- 方法比较：3 个方法、17 条来源。
- 关系路径：3 个节点、2 条证据。
- 研究空白：14 项、32 条来源。
- 所有来源均包含论文、页码、Chunk 和证据文本。

### 15.5 数据完整性

v0.5 主库验收在操作前创建 SQLite 一致性备份。迁移创建知识图谱三张表后执行增量图谱重建。比较重建前后：

- 论文 10 篇，文件哈希和状态一致。
- 页面 138、Element 1084、Chunk 924，数量一致。
- PDF 14 个文件的路径、大小和 SHA-256 清单一致。
- Chroma 6 个文件清单和 SHA-256 一致。
- CitationReference 431，CitationEdge 0。
- 真实 `.env` 未修改。

因此，主 SQLite 体积变化来自知识图谱表和图数据，而不是论文数据重建。

<!-- pagebreak -->

## 16. 部署说明

### 16.1 本地启动

```bat
start.bat
```

或分别运行：

```bat
start-backend.bat
start-frontend.bat
```

后端：`http://127.0.0.1:8000`  
前端：`http://127.0.0.1:5173`

### 16.2 环境

- Python 3.11/3.12
- Node.js 20+
- 可选 Tesseract OCR
- 完整本地 BGE-M3 模型
- OpenAI-compatible API Key

### 16.3 数据目录

- SQLite：`backend/data/netresearch.db`
- PDF：`backend/data/uploads`
- Chroma：`backend/data/chroma_db`

### 16.4 公网部署

当前材料不虚构公网地址。正式部署应增加：

- HTTPS 反向代理。
- 环境变量和密钥管理。
- 数据库与 Chroma 备份。
- 认证、权限和租户隔离。
- 监控、日志和资源限额。

### 16.5 运行与排障

| 现象 | 常见原因 | 处理方式 |
|---|---|---|
| API 请求失败 | 后端未启动或代理端口不一致 | 检查 8000/5173 端口和 Vite proxy |
| 向量检索空 | 模型或 Chroma 不可用 | 检查模型目录、Chroma 权限和一致性 |
| LLM 不返回 | API Key 缺失、超时或额度不足 | 检查后端环境变量和外部服务状态 |
| 扫描页无文本 | Tesseract 未安装或语言包缺失 | 安装 OCR 并检查 PATH，或保留失败状态 |
| 索引不一致 | 解析中断、旧 schema 或孤立向量 | 执行 consistency audit 和定向 rebuild |
| Agent 卡在运行 | Worker 中断 | 等待 lease 过期后恢复，检查 heartbeat |

### 16.6 生产化前置条件

正式公网运行前仍需补充认证、HTTPS、反向代理、数据库备份、Chroma 备份、API Key 托管、资源限额、日志聚合、监控告警和跨进程协调。当前验收环境是本地单机开发环境。

## 17. 项目创新点

1. 将页码、Chunk 和证据约束贯穿问答、综述、Agent 与知识图谱。
2. 对 Agent 使用持久化状态、租约、心跳、Generation fencing 和预算控制。
3. 在 SQLite 上实现带逐边证据的八类实体科研知识图谱。
4. 将本地全文与外部摘要证据严格区分。
5. 将科研知识图谱作为 Agent 只读工具，而不是独立展示页面。
6. 对真实数据覆盖不足和未实现能力作明确披露。

## 18. 当前局限和未来规划

### 当前局限

- CitationEdge 为 0，尚不是完整引用网络。
- 图谱主要为规则抽取，缺少 LLM 实体消歧和时间演化。
- 生成式 LLM 依赖外部 API，存在网络、成本和限流风险。
- 完整学术写作编辑器和文档导出未实现。
- 无正式认证、多租户和生产级部署编排。
- PDF 解析仍为内存加载。
- OCR、真实外部 LLM 和跨供应商兼容仍需更完整验收。

### 未来规划

1. 扩大真实论文语料和可靠引用边覆盖。
2. 增加实体别名、消歧、时间演化和外部论文图谱。
3. 建立 Alembic 迁移、备份恢复和 CI。
4. 增加完整写作、引用插入和 DOCX/PDF 导出。
5. 增加认证、权限、多用户隔离和可观测性。
6. 完善真实 OCR、LLM 供应商和网络依赖测试。

### 18.1 风险清单

| 风险 | 当前处理 | 后续方向 |
|---|---|---|
| LLM 幻觉 | 证据约束、来源校验、无证据拒绝 | 增加自动化事实与引用评测 |
| 外部 API 波动 | 超时、重试、错误状态、fallback | 多供应商策略和熔断 |
| SQLite/Chroma 不一致 | 内容哈希、审计、定向修复 | 统一任务事务和恢复日志 |
| 多进程写入 | 进程内协调和 SQLite lease | 独立任务队列和数据库服务 |
| CitationEdge=0 | 不制造边，图谱依赖共享实体 | 提升参考文献解析与真实语料覆盖 |
| OCR 复杂版面 | 页面状态和错误记录 | 版面模型、表格识别和人工校验 |
| 用户隐私 | 本地存储、Key 后端 | 认证、加密和租户隔离 |

## 结论

NetResearch AI 已经形成从本地论文数据、混合检索、证据问答、多文献综述到自主 Agent 和科研知识图谱的完整科研链路。项目在真实数据和浏览器环境中完成了可复核验收，同时对引用网络覆盖、外部模型依赖和未完成功能保持诚实边界。后续工作的重点是将当前个人科研 MVP 逐步提升为具备正式迁移、评测、部署和科研写作闭环的生产级工具。
