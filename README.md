# 知识图谱 V5

智云科技这一批数据（66 张 CSV + 74 篇文档 + 152 份 PDF 等）从零做一遍：**数据进得来 + 回答答得准**。
建单、路由、群聊、自动闭环不在 V5 的范围里。

## V4 归档（分支 `v4`）

同一个仓库里还有一个 `v4` 分支，放的是 V4 的最终状态（2026-12-15 停 V4 前，commit `380baf1`；原本在 `E:\项目\1`）。

- **agent 层**：`src_v4/agent_v4.py`（手写版）、`lc_agent.py`（LangChain 版）、`tools_v4.py`（工具层）、`mcp_server.py` / `mcp_client.py`（HTTP MCP，身份走 `X-Role` 头）、`web.py` + `web/`、`roles_v4.json`
- 配套：`semantic_v4.py`、`kg_v4.py`、`rows_v4.py`、`search_v4.py`、`rerank.py`、`eval_run_v4.py`、`ambiguity_probe.py`
- `docs/` 和 `data/v4/` 里 12-14 的未提交改动也在里面；每个文件干什么，看 `v4` 分支自己的 `README.md`

`v4` 分支和 `main` 的提交历史不相连（V5 是从 V4 拷了 96 个文件后另起的第一个提交）。只看 V5 不用管它；要翻 V4 的 agent 层就切到 `v4` 分支。

本机已把 `v4` 分支的当前快照（commit `380baf1`，247 个文件）导出到 `project-v5/v4/`，可直接翻 `v4/src_v4/` 下的 agent 层和工具层；需要继续更新时以 GitHub 的 `v4` 分支为准。

## 目录

```
tools/              数据处理脚本（按阶段跑，见下）+ common.py 共用配置 + run_pipeline.py 总控
  graph_web/        本地看图页面（index.html + vis-network.min.js）
ontology/           本体文件（v5_ontology.json 当前版本 + v5_ontology_v<版本>.json 归档，带 sha256）
docs/               设计文档；docs/数据处理方案-20261215.md 是方案总纲
web/                体验层（React + Vite + OpenUI）；mock API 在 web/mock/
```

## 一条龙：run_pipeline.py

```powershell
python tools/run_pipeline.py                 # 从 0 全跑
python tools/run_pipeline.py --list          # 看阶段
python tools/run_pipeline.py --start 5_vec   # 从某阶段往后
python tools/run_pipeline.py --only 8_ontology,9_selfcheck
```

- 每阶段跑完打印 ✓/✗ 和耗时；失败即停（`--continue-on-error` 可继续）
- 日志：`data/v5/logs/pipeline_<时间>.log`
- 开跑时先往 PG `pipeline_runs` 写一条 `status='running'`（带 `planned` 阶段列表、本体版本、git commit），每跑完一个阶段把结果追加进 `stages`；全部结束才改成 `ok`/`failed`（中途被杀/断电时 DB 里留着 running + 已完成的阶段）
- **中断续跑**：`python tools/run_pipeline.py --resume`（可带 run_id；不带取最近一条 running/failed 的）——按 `planned` 里第一个没 `ok` 的阶段接着跑，沿用同一个 run_id 和日志文件（日志追加）
- **失败不坏旧数据（影子表/原子切换）**：
  - `5_vec` 先建 `v5_chunks_new`、灌完建好索引，最后在一个事务里 `DROP TABLE v5_chunks; ALTER TABLE v5_chunks_new RENAME TO v5_chunks`（索引改名回旧名）；切换前旧表照常可读，失败/被杀只留一张 `_new` 残余（下次开跑自动清）
  - `6_graph` 建到 `<图>.new` 目录，关库后换名（旧图先改 `.old`，换好再删）；中途失败旧图不动
  - `7_detail` 的 `DELETE`+`INSERT` 原本就在同一个事务里，中途失败回滚，不会留半截明细
- **跑之前先把看图服务停掉**（它占着 Kuzu 文件）；脚本会查 8770 端口并提醒

## 本体版本化

`build_ontology.py` 把图里的本体抽成文件：**40 个节点类型**（中文名、源表、主键、属性）+ **58 个关系类型**（from → to、via 列；当前本体版本 `v1.2`）。

- 版本 + 内容 sha256：内容没变就不发新版本，变了顺序发 `v1.1`、`v1.2`…，旧版本留在 PG `ontology_version` 里
- 文件：`ontology/v5_ontology.json`（当前）+ `ontology/v5_ontology_v<版本>.json`（归档）

## 数据处理管线

| 阶段 | 脚本 | 做什么 | 输出 | 状态 |
|---|---|---|---|---|
| 0 | `build_jieba_dict.py` | 从新数据生 jieba 用户词典（501 词） | `data/v5/dict/user_dict.txt` | ✅ |
| 1 | `schema_probe.py` + `schema_overrides.json` | 字段级 schema：类型、唯一度、空值率、主键（68/68）、外键（自动推断 59 + 字典声明 75） | `data/v5/schema/schema.json` | ✅ |
| 2 | `pg_import.py` | 68 张表导入 PG `v5` 库：建表、主键约束、155 个索引、行数对账 | PG `v5` | ✅ |
| 3 | `chunk_md.py` | md 113 篇 → 778 块，带行号锚点 + entities | `data/v5/chunks/md_chunks.jsonl` | ✅ |
| 4 | `parse_pdf.py` · `parse_docs.py` | 合同 PDF 147 份 → 1,176 块（要素逐份和表对上）；docx / xlsx / log → 344 块；jsonl 6 份是表的导出版（不重复入库）。**PDF 有文本层直接用，没有的页面走 OCR 兜底**（`rapidocr_onnxruntime`，文本标 `[第N页 · OCR]`） | `data/v5/chunks/pdf_contracts.jsonl`、`docs_chunks.jsonl` | ✅ |
| 5 | `vec_build_v5.py` | md/pdf/docs 2,298 块编码进 PG：bge-m3 / 1024 维 / pgvector + HNSW，本机 RTX 4050 约 1 分钟；加上阶段 7 的 1,847 条摘要，`v5_chunks` 共 4,145 行 | PG 表 `v5_chunks` | ✅ |
| 6 | `build_graph_kuzu.py` | 建图（Kùzu 嵌入式）：40 张实体表 → 20,514 节点；58 种关系 → 45,112 条（含产品线、员工/部门/职级、负责人、客户/竞对/退款、模型版本→目录等） | `v5_export/kuzu/v5.kuzu` | ✅ |
| 6_incr | `build_graph_kuzu_incr.py` | 图增量：逐表比 PG 与图，只 CREATE 缺的节点/边（不重建、不删改；删改还是跑全量 6） | `v5_export/kuzu/v5.kuzu` | ✅ |
| 7 | `build_detail_summaries.py` | 6 张明细表按「月 × 对象」折成 1,847 条摘要进向量（不逐行）；薪酬/考勤标 `permission='hr'` | `v5_chunks`（detail_summary） | ✅ |
| 7_permissions | `apply_permissions_v5.py` | 权限包（`permission_packages.json`，68 表全覆盖）+ 文档块 `permission` 打标（rd/sales/admin/hr，按 doc_id 规则）；inbox 块保留入库时选的 permission 不被覆盖 | PG 权限中间表 + `v5_chunks.permission` + jsonl | ✅ |
| 7_fts | `build_fts_v5.py` | 关键词索引：jieba 词 + 中文二元组 + 字母数字串 → `tokens` / `tsv`(tsvector) + GIN（给 BM25 用） | `v5_chunks.tokens/tsv` | ✅ |
| 7b | `build_registry.py` | 实体注册表 20,514 + 别名证据 10,337（编号/全名/索引实体/语义）+ 冲突表（重名不作别名） | PG：`entity_registry`、`alias_evidence`、`alias_conflicts`、`entity_candidates` | ✅ |
| 7c | `semantic_alias.py` | 语义别名：候选词（jieba 切出、注册表没有）→ bge-m3 相似度 → 过阈值 0.80 且间距 ≥0.03 → 三道拦截（枚举值/词性/子序列）→ 写入 `method='semantic'` | `alias_evidence` 中语义别名 33 条 | ✅ |
| 4_inbox | `inbox_entry.py` | inbox 入口：`data/v5/inbox/` 文件 + `inbox_messages` 里 marked=true 的对话 → 切成 `inbox_chunks.jsonl`（跟 md/pdf 同字段）；agent 标的新名字进 `entity_candidates`（candidate）。**之后走同一条路**（5_vec/7_registry/7_semantic 不区分来源） | `data/v5/chunks/inbox_chunks.jsonl`、PG `inbox_items`、`entity_candidates` | ✅ |
| 8 | `build_ontology.py` | 本体文件 + 版本：40 节点类型 / 58 关系类型（当前 v1.2），sha256 判变化 | `ontology/v5_ontology_v1.2.json`、PG `ontology_version` | ✅ |
| 9 | `selfcheck_v5.py` | 自检回归 15 项（营收对齐、日账=月账、卡时、开票覆盖、成本分项、毛利率…） | `data/v5/selfcheck_report.md` | ✅ |

每个阶段脚本都能单独重跑；也可用 `run_pipeline.py` 一条龙（见上）。跑完 9 自检全绿才算数。

## 检索与 agent 工具层（12-17 ~ 12-18）

- `retrieve_v5.py`：三路召回（向量 bge-m3 / 关键词 BM25 / 字面锚点 ILIKE）→ RRF 融合（K=60，字面 1.5、其余 1.0）。每路先捞 120 条，**同一文档一路最多留 5 条**（防一行一块的日志吃空候选池），再截 30 条融合。`rerank=auto` 时粗排第一不够突出才过交叉编码器；纯关键词没有余弦，改看 BM25 分的相对差。
- `rerank_v5.py`：精排（本地 `BAAI/bge-reranker-v2-m3`，权重在 `E:\项目\models\bge-reranker-v2-m3`）。
- `grep_docs_v5.py`：原文件 grep 通道（`v5_search(mode="grep")`）。直接按关键词扫当前账号有权限的文本源文件（.md/.log/.yaml/.sql 等），返回文件+行号+上下文行；不加载向量模型。制度、条款、规则、编号、原话类问题用；PDF/docx/xlsx 仍走切片后的检索。权限仍按 `v5_chunks.source_file → permission` 一文件一权限过滤。
- `mcp_server_v5.py`：V5 数据 MCP 服务（Streamable HTTP，端口 8771，`X-V5-Token`）。13 个工具：`v5_search` / `v5_sql` / `v5_inbox_add` / `kuzu_query` / `describe`（目录、表字段、图结构）/ `resolve_entity` / `entity_facts`（一跳事实，full=true 全量档案）/ `compare` / `assess` / `metric_query`（自然语言或结构化指标）/ `table_query`（明细或聚合）/ `verify` / `link_query`。身份从平台委托头 `X-V5-User / X-V5-Timestamp / X-V5-Signature`（HMAC-SHA256，密钥 `V5_DELEGATION_SECRET`）验签取 uid，再按权限中间表（`v5_permission_defs / scopes / tables / user_permissions`）过滤。
- `retrieval/actor.py`：权限包 → retrieval 动态角色配置（`policy.role_config` 在 actor 上下文里按权限包覆盖 `data_tables` / `doc_permissions` / `graph_labels` / `redact_attributes`）。角色键由 scope 推出（销售行级、指标门禁、RD 合同金额脱敏沿用既有逻辑）；员工绑定在 `tools/permission_packages.json` 的 `profiles`（demo_sales→EMP-0096 等）。`v5_sql` 对有行级/脱敏的账号禁查那些表（sales 的 contract/order/receipt/customer 等、rd 的 contract），改走会过滤的结构化工具。
- `ingest_jobs.py`：inbox 小后台（表 `ingest_jobs`：入队 → 4_inbox → 新块向量化 + 关键词索引）；MCP 启动时自带轮询线程。
- `eval_retrieval_v5.py`：11 道文档题的检索评测（hit@1/3/5、MRR），金标按 sources 反查，题量小只看方向。

## 本地看图

```bash
python tools/graph_view.py        # http://127.0.0.1:8770
```

Cypher 输入框、图/表切换、点节点看属性、双击展开邻居、全库概览、核心实体图、全量密度图。
只读打开图文件。

## 体验层（P0/P1/P2/P3 + 第一阶段 + P2.1/P2.2a/P2.2b/P2.2c-1/P2.2c-2/P2.2c-3a/P2.2c-3b 真实接入）

`web/` 是 React + Vite + TypeScript 体验层；第一阶段已通过 `agent/` + `retrieval/` 接上 V5 文档/图谱，P2.1 接上四类核心指标，P2.2a 给 boss 接上单表通用查询，P2.2b 补齐更多指标，P2.2c-1 打开 admin/rd 角色级表格权限，P2.2c-2 接入个人销售账号与本人名下表格范围，P2.2c-3a 开放销售本人指标，P2.2c-3b 补齐销售图谱/文档本人范围和经营金额，保留 V4 智能体层架构：

```text
web → agent（lc_agent 默认 / agent_v4 兜底）→ MCP(8765) → retrieval → PG v5 + Kuzu
```

真实模式（项目根目录）：

```powershell
.venv\Scripts\python.exe -m agent.mcp_server   # 终端 1：MCP 工具，8765
.venv\Scripts\python.exe -m agent.server       # 终端 2：API，8787
cd web
npm run dev                                    # 终端 3：http://127.0.0.1:5173
```

LLM 配置在项目根 `.env` 的 `LLM_BASE` / `LLM_API_KEY` / `LLM_MODEL`；本机当前使用用户的中转站 DeepSeek，模型 `deepseek-v4.1-flash`。演示角色账号：`boss` / `sales` / `rd` / `admin`，密码任意非空（`pm` 已删除）。个人销售账号需先执行 `.venv\Scripts\python.exe scripts\init_app_users.py`；示例 `sales_0096 / demo`，只看到本人名下表格数据。

只做前端离线开发时仍可用 `cd web && npm run mock`；E2E 会使用隔离的 mock(8797) 与 Vite(5174)，并通过 `--bypass-lock` 在真实 Vite 也在运行时独立启动，不会占用真实 API。

已实现：

- `/login` 四角色登录（boss / sales / rd / admin），token 由服务端解析出角色
- `/chat` 首屏提问 → 对话；答案对象化（不是五段式模板）
- 内联引用 chip，点击打开右侧“来源”面板
- 右侧工作区可向左拖拽加宽，宽度记忆
- 数据 / 图谱 / 来源三个 tab；图表用 ECharts
- `/graph` 独立全屏图谱，支持搜索、类型筛选、1–3 跳、力导向/环形
- P2：`AgentResult.blocks` 确定性映射成 OpenUI Lang，`@openuidev/react-lang` 按 SSE `ui` 事件流式渲染；`ui=false` / 解析失败回退 `AnswerView`
- P3：多会话历史（按用户隔离）、图表点击联动过滤、Markdown/JSON/CSV 导出、无障碍、Playwright E2E（`npm run e2e`）
- 第一阶段真实接入（2026-12-17）：`describe` / `search_docs` / `ask_kg` 三个 V5 工具；文档权限按 `v5_chunks.permission`、图谱按角色标签和字段脱敏；SSE 不暴露模型 thought，结果走本地 OpenUI composer
- P2.1 指标真实接入（2026-12-17）：`ask` 支持 boss 的分产品线营收 / Top 客户 / 在职人数 / 合同状态，admin 只开放在职人数；结果自动带表格、图表、合计和指标来源，工作区“数据”tab 可直接打开
- P2.2a 通用表格真实接入（2026-12-17）：boss 可用单表只读 `find_rows` / `aggregate`，支持等值筛选、count/sum/avg/min/max 和最多两个字段分组；范围为 68 张业务表，结果投影成表格/图表和 `table` 来源
- P2.2b 指标扩展（2026-12-17）：`ask` 新增毛利率、预算执行、API 用量与错误率、GPU 利用率；boss 全部，admin 可用预算执行，rd 可用 API/GPU，sales 仍无指标工具
- P2.2c-1 角色级表格权限（2026-12-17）：admin 开放 14 张表白名单、rd 开放 37 张，RD 的 `contract.total_amount` 在通用表格层隐藏；sales 仍空，等个人账号行级范围
- P2.2c-2 个人销售账号（2026-12-17）：`app_user` + PBKDF2 登录，销售个人会话带 `employeeId`；销售开放 5 张表通用查询，`find_rows` / `aggregate` 在服务端按本人合同/订单/回款/客户/跟进做行级过滤；无绑定的销售角色账号会被拒绝
- P2.2c-3a 销售本人指标（2026-12-17）：个人销售账号的 `ask` 开放本人 Top 客户营收、本人合同状态分布；无 employeeId 或旧 sales 角色账号被拒绝
- P2.2c-3b 销售图谱/文档/经营金额（2026-12-17）：图谱实体和文档检索按本人合同/客户/线索范围过滤；`ask` 增加本人营收、回款、逾期回款、订单金额；旧 sales 账号只保留共享目录类和 SOP
- 第 3 步判断类工具（2026-12-18）：新增 `verify`（按表列聚合或指标重算并比对说法数字）、`profile`（实体一跳档案按关系分组）、`compare`（多实体同维度横向对照）、`assess`（单实体跨表可计算维度，只给数不下结论）；权限沿用图谱/表格/指标三重边界
- 真实模型 E2E（2026-12-18）：`cd web && npm run e2e:real`（`playwright.real.config.ts` + `e2e-real/`，自动检查/拉起 MCP 8765 与 API 8787，Vite 5175 直连真实 API，不使用 mock），覆盖指标问答、`verify` 已核验、`assess/compare` 判断类工具与销售个人账号
- 后续阶段：黄金集继续覆盖权限/否定/澄清场景；个人账号扩展到 admin/rd/boss

接口契约见 [docs/体验层接口契约.md](docs/体验层接口契约.md)。mock 仍覆盖营收、Top 客户、组织、合同、故障文档、薪酬权限、歧义澄清，供离线开发和 E2E 使用。OpenUI 组件库提示词快照在 `web/openui-system-prompt.md`，校验：`npm run openui:verify`，E2E：`cd web && npm run e2e`。

## 注意：Kùzu 图文件的路径

Kùzu 0.11.3 打不开含中文的绝对路径（实测 `E:\项目\...` 报 Error 3）。现在全链路统一用相对 ASCII 路径：

- 默认 `V5_GRAPH_PATH=v5_export/kuzu/v5.kuzu`（项目根下相对路径）
- `retrieval/graph_v5.py`、`tools/build_graph_kuzu.py`、`tools/build_ontology.py`、`tools/graph_view.py` 都从 `V5_GRAPH_PATH` 读取；相对路径会自动切到项目根再打开
- 重新建图直接跑 `python tools/run_pipeline.py --only 6_graph,8_ontology,9_selfcheck`（先停掉占用图的 Agent/MCP/看图服务），不需要 `E:` 联接或手工拷贝
- 如必须使用绝对路径，把 `V5_GRAPH_PATH` 设成纯 ASCII 路径，否则脚本会直接报错提示

`.env` 同时支持 `V5_DATA_DIR`（数据目录，默认项目内 `新数据`）、`V5_EMBED_MODEL_PATH`（默认 `models/bge-m3`）、`V5_EMBED_DEVICE`（`cpu`/`cuda`，cuda 不可用自动回退 cpu）、`V5_API_PORT` / `V5_MCP_PORT`。

Kùzu 另外两个坑：表名/列名撞 Cypher 保留字（`order`、`end`）要加反引号；**不支持复合主键**，所以每张节点表额外有一列 `_key`（主键值拼起来）当主键。

## 依赖

数据处理侧沿用 3.12 环境；第一阶段 agent/检索的本机环境是项目根 `.venv`（Python 3.10，继承本机 Anaconda 的 `psycopg2` / `kuzu` / `torch` / `transformers`，新增 `mcp` / `httpx2` / `langchain` / `langchain-openai`）。`.venv` 和 `.env` 都不入库。

数据库：PostgreSQL 17（库名 `v5`，含 `vector` 扩展）；图库 Kùzu 0.11.3（嵌入式，无服务）。
模型：`BAAI/bge-m3`（本地缓存，离线加载）。

## 增量入口：inbox（只是入口，路还是同一条）

**一个管线，多一个入口**：`4_inbox` 把来料变成跟 md/pdf 同格式的块（`inbox_chunks.jsonl`），
后面的 5_vec / 7_registry / 7_semantic 原样处理，不区分来源。

| 入口 | 怎么进 | 准入 |
|---|---|---|
| 文件 | 丢进 `data/v5/inbox/`（`.md .txt .docx .pdf .xlsx`） | 放进目录 = 被标记了 |
| 对话 | PG 表 `inbox_messages(text, source, occurred_at, permission, entities, marked)` | **只有 `marked = true` 的才准入** |

```sql
INSERT INTO inbox_messages (text, source, permission, entities, marked)
VALUES ('…', '群聊:xxx', 'internal', ARRAY['新客户名'], true);
```

跑 `run_pipeline.py` 就会带上（或 `--only 4_inbox,5_vec,...`）。

- 按内容 sha256 去重；条目本体存在 PG（`inbox_items`），全量重建不会丢
- **候选**：agent 在 `entities` 里标的新名字 → `entity_candidates`（`status='candidate'`），**不进 `entity_registry`、不进图**；
  7_registry 重建时不会冲掉候选表
- **候选标签跟着块走**：inbox 块上有 `candidate_entities text[]`（这条消息里被标成候选的名字），检索拿到块就能看出哪个名字是候选；非 inbox 块为 NULL
- 检索能看到（`v5_chunks` `chunk_type='inbox'`，带 `permission`），但统计/聚合不算它
- **数据域 dataset**：`v5_chunks.dataset` 列（默认 `synthetic`＝拟造的 V5 演示公司）。inbox 子目录的第一层名字就是 dataset：`data/v5/inbox/real/制度 规范/…`、`data/v5/inbox/real/组织架构/…` 入到 `dataset='real'`（真实企业，2026-12-22 入：13 个 docx → 67 块）；根目录直接放的文件仍是 `synthetic`。`v5_search` 和 `describe` 的 `dataset` 参数默认 `synthetic`，问真实企业时传 `real`，两边检索/文档清单不混。
- **grep 的解析文本临时目录**：`data/v5/tmp_text/`（`V5_TEXT_TMP_DIR` 可覆盖）——inbox_entry 给 inbox 文件写一份同名 `.txt`（相对 source_file 路径）；grep 先找源文件，找不到/非纯文本（docx/pdf/xlsx）就读这里的解析文本（行号按解析文本行）。后续文档统一到一个目录时把这个临时目录转正/把 env 指过去即可。
- 转正三条路：累计 ≥3 次 / 有带编号的证据 / 人点一下

## 约定

- **派生文件不入库**（见 `.gitignore`）：schema.json、chunks、向量、图文件都在本地，脚本重跑就能出来
- 配置看 `.env.example`，真值放本地 `.env`；脚本通过 `tools/common.py` 读取 `.env`（不覆盖已有进程环境变量）
- 数据源：`V5_DATA_DIR` 优先，否则项目内 `新数据/`（只读，不改）。**源数据、派生文本产物、PG dump 和图（LFS）都已入库，一次 clone 即可还原，见 `docs/数据与恢复说明.md`**

## 状态

- **v5.2-检索与工具（2026-12-18）**：混合检索（向量 + BM25 + 字面 / RRF / 每文档配额 5 / 按需 rerank）、关键词索引阶段 `7_fts`、图增量阶段 `6_graph_incr`、V5 MCP 服务（7 工具，委托身份 + 权限中间表）、inbox 增量任务；日志摘要块补等级分布与少数等级行摘录（`parse_docs.py`）、权限包拆分与 `7_permissions` 打标阶段。管线 17 阶段，自检 15/15。
- **v5.1-inbox（2026-12-15）**：在 v5.0-data 之上加了
  - 语义别名层（`semantic_alias.py`，6 个别名 / 28 条证据）
  - PDF OCR 兜底（有文本层不用，没有的页面走 rapidocr，标 `[第N页 · OCR]`）
  - inbox 增量入口（`4_inbox`：inbox 文件目录 + `inbox_messages` 标记过的对话 → 同一条管线；新名字只进候选；候选标签 `candidate_entities` 挂在 chunk 上）
  - 管线 14 阶段，自检 15/15
- v5.0-data：数据处理终版（13 阶段）
  - 68 表 / 90,601 行 · 文档块 2,298 + 明细摘要 1,847 = 向量 4,145
  - 图 20,514 节点 / 45,112 边 · 本体 v1.2（40 类型 / 58 关系）
  - 别名证据 10,337 条（编号 / 全名 / 索引实体 / 语义）
- 2026-12-18 数据/本体修补：
  - 补齐 `product` / `contract` / `order` → `product_line` 三条血缘关联，重建 Kùzu 图并发布本体 `v1.1`
  - 图谱三元组补全（本体 `v1.2`）：补齐员工→部门/职级、部门负责人、小组→部门/负责人、负责人（线索/合同/项目/缺陷）、资产使用部门、实验工程师、采购申请部门/审批人、竞对客户、退款客户，以及 `model_version → model_catalog` 组合键关联；40 个节点类型全部接入关系网，`REL_ZH` 与图谱 58 条关系一一对应
  - `数据字典.yaml` 新增 `business_rules`（产品线覆盖范围、业务线映射、营收/开票/回款/毛利率口径），年度复盘文档毛利率修正为加权口径 34.8%
  - 路径/配置统一：`tools/common.py` + `V5_GRAPH_PATH` / `V5_DATA_DIR` / `V5_EMBED_DEVICE`，`.env.example` 去除旧 V4 配置；README 与 `run_pipeline --start` 对齐
- 已完成：智能体层第一阶段（V5 文档 + 图谱，V4 架构；LangChain 默认、手写兜底）
- 已完成：P2.1 指标问答（`ask` 四类指标 + 工作区图表/表格 + 角色门禁）
- 已完成：P2.2a 通用表格工具（boss 单表 `find_rows` / `aggregate` + 表格/图表投影）
- 已完成：P2.2b 指标扩展（毛利率/预算执行/API 用量/GPU 利用率 + 角色门禁）
- 已完成：P2.2c-1 角色级通用表格权限（admin 14 张、rd 37 张白名单 + RD 字段脱敏；sales 暂空）
- 已完成：P2.2c-2 个人销售账号（`app_user` + PBKDF2）和通用表格销售本人行级过滤
- 已完成：P2.2c-3a 销售本人 Top 客户、合同状态指标（个人账号行级范围）
- 已完成：P2.2c-3b 销售图谱/文档本人范围和本人营收/回款/订单金额
- 已完成：第 3 步判断类工具 `verify` / `profile` / `compare` / `assess`
- 已完成：真实模型问答纳入 Playwright E2E（`npm run e2e:real`）
- 下一步：黄金集扩展到更多权限/否定/澄清场景；个人账号扩展到 admin/rd/boss 与更多销售拆分维度


---

## 平台层（原 `platform` 分支，已整合进 `main`）

当前工作树同时包含两套入口：

- **V5 数据底座与 Agent 入口**：上文中的 `agent/`、`retrieval/`、`web/`、`tools/mcp_server_v5.py`。
- **Yuxi 平台 + 体验层接口服务**：`backend/`、`docker/`、`docker-compose*.yml`、`experience/`、`scripts/seed_v5.py`。

平台分支的原始说明完整保存在 [`PLATFORM_README.md`](PLATFORM_README.md)；体验层接口适配与启动方式见 [`experience/README.md`](experience/README.md)。V5 数据 MCP（8771）与 PostgreSQL（5432）继续由本仓库的 V5 数据包提供。
