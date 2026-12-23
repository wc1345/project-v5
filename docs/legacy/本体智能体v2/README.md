# 本体智能体v2

五层架构重构版：`raw 唯一源 → 三元组 → 本体 → 四通道检索 → 智能体 → 体验`。
与旧版 `ai企业/` 完全独立，旧版仅作为对照基线保留。

## 目录

```
本体智能体v2/
├── dsh/                 服务代码（沿用 dsh 包名，降低搬迁成本）
│   ├── ontology/        ontology.yaml（67 对象 / 27 关系 / 17 指标）
│   ├── config/          角色、指标、展示名、关系标签
│   └── static/          /ui 与 /login
├── data_gen/            raw → 三元组 → clean 的构建脚本（P2 完善）
├── data/
│   ├── raw/             唯一源：structured/（68 张表）+ legacy_samples/ + manifest.yaml
│   ├── build/           baseline.json、构建报告（clean 为构建产物）
│   └── db/              ai_company_v2.db（当前为 P0 快照）
├── tests/               预留：新增测试放这里或 dsh/test_*.py
├── docs/                方案与进度说明
└── tools/               基线、manifest、启动与测试脚本
```

## 快速开始

```powershell
# 全量回归（离线，不依赖服务）
.\tools\test.ps1

# 生成本体草案（已有产物，评审后以 YAML 为准）
..\ai企业\.venv\Scripts\python.exe data_gen\gen_ontology_draft.py

# 校验本体与映射
..\ai企业\.venv\Scripts\python.exe -m dsh.kg_ontology

# 从 raw 重建 clean + DB（P2）
..\ai企业\.venv\Scripts\python.exe data_gen\build_from_raw.py

# P2.5 业务表字段回填 + 逐字段重建校验 + 应用回 structured
..\ai企业\.venv\Scripts\python.exe data_gen\backfill_tables.py
..\ai企业\.venv\Scripts\python.exe data_gen\build_from_tables.py
..\ai企业\.venv\Scripts\python.exe data_gen\apply_backfill.py

# 生成文档语料与 FTS5 索引（P4）
..\ai企业\.venv\Scripts\python.exe data_gen\gen_docs.py
..\ai企业\.venv\Scripts\python.exe data_gen\build_rag.py

# 构建 pgvector 向量索引（P5）
..\ai企业\.venv\Scripts\python.exe data_gen\build_vectors.py

# G1 语料增量门禁
..\ai企业\.venv\Scripts\python.exe tools\build_g1.py
..\ai企业\.venv\Scripts\python.exe dsh\test_g1.py

# 检索评测（60 题，BM25 / 向量 / RRF）
..\ai企业\.venv\Scripts\python.exe tools\eval_retrieval.py --gate

# 精排 A/B（60 题，RRF / 按需精排 / 强制精排；默认关闭，评测结论见文档）
..\ai企业\.venv\Scripts\python.exe tools\eval_rerank.py

# 验收评测（220 题，五类；门禁见 docs/P6-验收-完成说明.md）
..\ai企业\.venv\Scripts\python.exe tools\build_acceptance_gold.py
..\ai企业\.venv\Scripts\python.exe tools\eval_acceptance.py --gate

# LLM 综合抽检（50 条，需中转站可用）
..\ai企业\.venv\Scripts\python.exe tools\eval_llm_synth.py --gate

# 冻结 P0 基线
..\ai企业\.venv\Scripts\python.exe tools\snapshot_baseline.py

# 启动服务（默认 8011，避免与旧服务 8010 冲突）
.\tools\run.ps1 -Port 8011
```

> 当前复用 `..\ai企业\.venv` 的依赖；后续可在本目录创建独立 `.venv`。
> 运行密钥放本目录 `.env`（已 gitignore），不要提交。

## 当前状态（P0 + P1 + P2 + P2.5 + P3 + P3.5 + P3.6 + P3.7 + P4 + P5 + G1 + P6 + 检索评测 + 精排评测 + 验收 + LLM 抽检 + L5 已完成）

- 代码与数据独立搬迁，旧项目未改动；
- `data/raw/canonical/`：唯一构建源（138,474 对象 / 172,020 关系）；
- `data/raw/tables_aligned/`：67 张业务表回填治理字段 + `canonical_id`，可逐字段重建 canonical；
- `data/raw/structured/`：已应用回填结果；P2.5 之前的原表备份在 `data/raw/structured_pre_p25/`；
- `data/raw/docs/`：300 篇模拟企业文档（6 域 × 50，frontmatter 标注 synthetic）；
- `data/db/rag.db`：300 doc / 2,404 子块 / FTS5 索引；
- `onto.rag_chunk_vec`：2,404 × 1024 维向量 + HNSW（pgvector）；
- `data/db/ai_company_v2.db`：从 raw 重建，逻辑指纹与 P0 完全一致；
- `dsh/ontology/ontology.yaml`：67 对象、27 关系、17 指标、5 档权限；
- `dsh/kg_semantic_ext.py`：语义层 15 → 31 类；
- 工具层：8 个（search / spec_query / walk / evidence / enumerate / text_search / cite / answer）；
- P3.6：provenance gate（walk/evidence/cite 的 id 必须来自前序工具）+ 五段式【数据】段单位/数字校验；
- P3.7：空结果分型降级（spec→search/walk 或引擎、walk→evidence、text/enumerate 不降级），trace 带 `degrade`；
- 文档检索：BM25 top20 + 向量 top20 → 加权 RRF(k=60，w_vec=0.3) → top5；
- 意图边界：`薪资/金额/多少/状态…` 等取数词 + “怎么/如何” 按取数处理，不触发文档检索
  （曾把 10 条无关制度段落当答案）；真正的“流程/制度/条款”问法仍走文档；
- 章节召回：文档族锚定（采购规范 → 采购制度）+ 章节回补；只在“题目点名文档族没排首位”时介入，
  已命中的排序不动（D-024 gold 首条仍为 `DOC-FINANCE-0004 §教训`）；
- 维度取值过滤：`试用合同有几个/有哪些` 按 `cont_type` 过滤（61 条，不是全库 400）；
  枚举返回过滤后总数并展示标题，不再把 LIMIT 50 当总数；
- 对象 ID 直查：`HT-0001 / DEP-004` 走 search→evidence 出对象卡片（名称列是编码或中文都能命中），
  查不到就拒答、越权交给工具层拦截；
- MCP：`python -m dsh.kg_mcp`（stdio，8 个工具，`tools/list` 与 HTTP `/api/tools/call` 同源）；
  客户端不支持 cwd/env 时用 `tools/mcp_server.py` 启动器（绝对路径 + `KG_MCP_ROLE`）；
  `KG_MCP_ROLE=sales` 可固定角色（工具清单自动去掉 role 参数、调用忽略客户端 role），
  `tools/call` 写 `entry=mcp` 审计；协议版本 2024-11-05 / 2025-03-26 / 2025-06-18 协商；
- 对话：中转站 `deepseek-v4.1-flash`；Embedding：SiliconFlow `bge-m3`；
- LLM 综合回答：只对解释/文档类开启，6s 超时；数字/引用校验不通过即退回工具答案；
- LLM 抽检（50 条）：事实 100%、数字错误 0%、引用 100%、拒答 100%、泄漏 0、P95 6.5s；
- L5 `/ui`：五段式渲染、引用卡片、工具轨迹、agent/拒答/fallback 模式徽标；
- G1：图谱单独 0/20，混合检索 20/20，agent 20/20；
- 检索评测（60 题）：BM25 100%/80%、向量 82%/47%、RRF 98%/87%（Recall@5 / Hit@1）；
- 精排评测（60 题）：RRF 98%/87%；保留 Top1 仍 98%/87%（无增益），全量重排 100%/65%；
  运行态只对长问题（>40 字）触发并保留 Top1（触发率 8%，Recall/Hit@1 与 RRF 持平）；
  分差触发需显式 `KG_RERANK_GAP_TRIGGER=1`（评测用），测试/评测默认关闭；
- 验收评测（220 题）：事实 **100%**、引用 100%、拒答 100%、越权泄漏 0、意图 100%、P95 473ms、单位 100%；
- 运行时治理：`/api/agent/ask` 默认走 agent；问答写 JSONL 审计（请求 id/工具轨迹/耗时/引用数）；`/health` 汇总主库/文档/向量/本体/开关；
- 配置来源：`.env` 由 `kg_config.load_env_file()` 统一注入（真实环境变量优先），`/health` 能看到 `embed_model`；
- 测试对齐：生产 agent 由 `test_agent_v2.py` 守住（11 条严格项 + 1 条基线缺口）；旧 `kg_agent.py` 仅保留 `test_legacy_agent.py` 做历史对照；
- 版本控制：v2 已入库（代码/文档/语料 2.8MB；DB、构建产物、审计日志不入库）；
- SSE 流式：`POST /api/agent/stream` 按 `route → plan → step/tool → answer+basis(工具) → answer_update(LLM) → data/basis(最终) → done` 推送；
  `answer`/`basis` 在工具阶段就下发（实测 ~1.2s 出答案+引用，最终帧 ~7s），`/ui` 用同一气泡原地更新；
  与 `/api/agent/ask` 共用一条 agent 链路（角色只认 token、答案只来自工具）；失败回退一次性接口；
- P2.5：65 表按主键、2 表按位置；首次回填补 7,286 条边，apply 后重复回填 0 冲突 / 0 缺口；
  重建校验 138,474 / 172,020 逐字段 **0 不一致**；
- 回归：全量 **873/873** 通过（离线；HTTP 冒烟 24 条需服务在运行时另计），其中 agentv2 11 条、legacy 44 条、SSE 32 条、MCP 20 条、P4 25 条、P3.5 43 条。

## 数据口径

- `raw/canonical` 是唯一构建源；`clean` 与 `db` 都是构建产物；
- `raw/tables_aligned` 是回填产物，已 apply 回 `raw/structured`；原表全量备份在 `raw/structured_pre_p25/`；
- 文档数字只作引文展示，数值问答仍以图谱为准；
- embedding 不可用时自动退化为纯 BM25；LLM 不可用时退回工具答案。

## 下一步

1. **精排调优（可选）**：当前保留 Top1 开关下无增益（98%/87%），可换领域 cross-encoder 后重跑 A/B；
2. **体验与性能**：SSE 已拆成 `answer → answer_update`；剩余是最终帧仍等 LLM 超时（默认 6s），
   可做“超时即收尾”或逐字输出；文档检索主要耗时在 embedding 通道（~1s），可加查询向量缓存；
3. **安全加固**：登录频控/锁定、收紧 CORS、NL→SQL 兜底默认关闭；
4. **多跳排名缺口**：`研发中心人数最多团队里谁负责项目最多` 仍答成部门→项目列表（`test_agent_v2.py` 基线项）；
