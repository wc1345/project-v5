# 知识图谱 V5

智云科技这一批数据（66 张 CSV + 74 篇文档 + 152 份 PDF 等）从零做一遍：**数据进得来 + 回答答得准**。
建单、路由、群聊、自动闭环不在 V5 的范围里。

## V4 归档（分支 `v4`）

同一个仓库里还有一个 `v4` 分支，放的是 V4 的最终状态（2026-12-15 停 V4 前，commit `380baf1`；原本在 `E:\项目\1`）。

- **agent 层**：`src_v4/agent_v4.py`（手写版）、`lc_agent.py`（LangChain 版）、`tools_v4.py`（工具层）、`mcp_server.py` / `mcp_client.py`（HTTP MCP，身份走 `X-Role` 头）、`web.py` + `web/`、`roles_v4.json`
- 配套：`semantic_v4.py`、`kg_v4.py`、`rows_v4.py`、`search_v4.py`、`rerank.py`、`eval_run_v4.py`、`ambiguity_probe.py`
- `docs/` 和 `data/v4/` 里 12-14 的未提交改动也在里面；每个文件干什么，看 `v4` 分支自己的 `README.md`

`v4` 分支和 `main` 的提交历史不相连（V5 是从 V4 拷了 96 个文件后另起的第一个提交）。只看 V5 不用管它；要翻 V4 的 agent 层就切到 `v4` 分支。

## 目录

```
tools/              数据处理脚本（按阶段跑，见下）+ run_pipeline.py 总控
  graph_web/        本地看图页面（index.html + vis-network.min.js）
ontology/           本体文件（v5_ontology_v1.0.json = 当前版本，带 sha256）
docs/               设计文档；docs/数据处理方案-20261215.md 是方案总纲
```

## 一条龙：run_pipeline.py

```powershell
python tools/run_pipeline.py                 # 从 0 全跑，约 90 秒
python tools/run_pipeline.py --list          # 看阶段
python tools/run_pipeline.py --from 5_vec    # 从某阶段往后
python tools/run_pipeline.py --only 8_ontology,9_selfcheck
```

- 每阶段跑完打印 ✓/✗ 和耗时；失败即停（`--continue-on-error` 可继续）
- 日志：`data/v5/logs/pipeline_<时间>.log`
- 每次运行记一行进 PG `pipeline_runs`（run_id、起止、状态、各阶段、本体版本、git commit）
- **跑之前先把看图服务停掉**（它占着 Kuzu 文件）；脚本会查 8770 端口并提醒

## 本体版本化

`build_ontology.py` 把图里的本体抽成文件：**40 个节点类型**（中文名、源表、主键、属性）+ **39 个关系类型**（from → to、via 列）。

- 版本 + 内容 sha256：内容没变就不发新版本；变了发 `v1.1`，旧版本留在 PG `ontology_version` 里
- 文件：`ontology/v5_ontology.json`（当前）+ `ontology/v5_ontology_v<版本>.json`（归档）

## 数据处理管线

| 阶段 | 脚本 | 做什么 | 输出 | 状态 |
|---|---|---|---|---|
| 0 | `build_jieba_dict.py` | 从新数据生 jieba 用户词典（501 词） | `data/v5/dict/user_dict.txt` | ✅ |
| 1 | `schema_probe.py` + `schema_overrides.json` | 字段级 schema：类型、唯一度、空值率、主键（68/68）、外键（59 推断 + 56 声明） | `data/v5/schema/schema.json` | ✅ |
| 2 | `pg_import.py` | 68 张表导入 PG `v5` 库：建表、主键约束、155 个索引、行数对账 | PG `v5` | ✅ |
| 3 | `chunk_md.py` | md 71 篇 → 484 块（71 摘要 + 413 小节），带行号锚点 + entities | `data/v5/chunks/md_chunks.jsonl` | ✅ |
| 4 | `parse_pdf.py` · `parse_docs.py` | 合同 PDF 147 份 → 1,176 块（要素逐份和表对上）；docx 9 + md 3 + xlsx 7 + log 4 → 348 块；jsonl 6 份是表的导出版（不重复入库）。**PDF 有文本层直接用，没有的页面走 OCR 兜底**（`rapidocr_onnxruntime`，文本标 `[第N页 · OCR]`） | `data/v5/chunks/pdf_contracts.jsonl`、`docs_chunks.jsonl` | ✅ |
| 5 | `vec_build_v5.py` | 1,961 块编码进 PG：bge-m3 / 1024 维 / pgvector + HNSW，4060 上 30 秒 | PG 表 `v5_chunks` | ✅ |
| 6 | `build_graph_kuzu.py` | 建图（Kùzu 嵌入式）：40 张实体表 → 20,514 节点；39 种外键边 → 41,093 条 | `data/v5/graph/v5.kuzu` | ✅ |
| 7 | `build_detail_summaries.py` | 6 张明细表按「月 × 对象」折成 1,847 条摘要进向量（不逐行）；薪酬/考勤标 `permission='hr'` | `v5_chunks`（detail_summary） | ✅ |
| 7b | `build_registry.py` | 实体注册表 20,514 + 别名证据 8,449（编号/全名/索引实体）+ 冲突表 152（重名不作别名） | PG：`entity_registry`、`alias_evidence`、`alias_conflicts`、`entity_candidates` | ✅ |
| 7c | `semantic_alias.py` | 语义别名：候选词（jieba 切出、注册表没有）→ bge-m3 相似度 → 过阈值 0.80 且间距 ≥0.03 → 三道拦截（枚举值/词性/子序列）→ 写入 `method='semantic'` | `alias_evidence` +28 条 / 6 个别名 | ✅ |
| 4_inbox | `inbox_entry.py` | inbox 入口：`data/v5/inbox/` 文件 + `inbox_messages` 里 marked=true 的对话 → 切成 `inbox_chunks.jsonl`（跟 md/pdf 同字段）；agent 标的新名字进 `entity_candidates`（candidate）。**之后走同一条路**（5_vec/7_registry/7_semantic 不区分来源） | `data/v5/chunks/inbox_chunks.jsonl`、PG `inbox_items`、`entity_candidates` | ✅ |
| 8 | `build_ontology.py` | 本体文件 + 版本：40 节点类型 / 39 关系类型，sha256 判变化 | `ontology/v5_ontology_v1.0.json`、PG `ontology_version` | ✅ |
| 9 | `selfcheck_v5.py` | 自检回归 15 项（营收对齐、日账=月账、卡时、开票覆盖、成本分项、毛利率…） | `data/v5/selfcheck_report.md` | ✅ |

每个阶段脚本都能单独重跑；也可用 `run_pipeline.py` 一条龙（见上）。跑完 9 自检全绿才算数。

## 本地看图

```bash
python tools/graph_view.py        # http://127.0.0.1:8770
```

Cypher 输入框、图/表切换、点节点看属性、双击展开邻居、全库概览、核心实体图、全量密度图。
只读打开图文件。

## 注意：Kùzu 图文件的路径

Kùzu 0.11.3 打不开含中文的路径（实测 `E:\项目\...` 报 Error 3）。所以本地建了一个目录联接：

```
mklink /J E:\v5_graph "E:\项目\v5\data\v5\graph"
```

脚本走 `E:\v5_graph\v5.kuzu`，文件实际落在 `data/v5/graph/`。**新机器上要先执行这条 mklink。**

Kùzu 另外两个坑：表名/列名撞 Cypher 保留字（`order`、`end`）要加反引号；**不支持复合主键**，所以每张节点表额外有一列 `_key`（主键值拼起来）当主键。

## 依赖

Python 3.12（`E:\项目\.venv`）：`psycopg2` `pyyaml` `jieba` `python-docx` `openpyxl` `pymupdf` `kuzu` `torch`(cu130) `transformers`。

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
- 转正三条路：累计 ≥3 次 / 有带编号的证据 / 人点一下

## 约定

- **派生文件不入库**（见 `.gitignore`）：schema.json、chunks、向量、图文件都在本地，脚本重跑就能出来
- 配置看 `.env.example`，真值放本地 `.env`
- 数据源：`D:\模拟数据\新数据`（只读，不改）

## 状态

- **v5.1-inbox（2026-12-15）**：在 v5.0-data 之上加了
  - 语义别名层（`semantic_alias.py`，6 个别名 / 28 条证据）
  - PDF OCR 兜底（有文本层不用，没有的页面走 rapidocr，标 `[第N页 · OCR]`）
  - inbox 增量入口（`4_inbox`：inbox 文件目录 + `inbox_messages` 标记过的对话 → 同一条管线；新名字只进候选；候选标签 `candidate_entities` 挂在 chunk 上）
  - 管线 14 阶段，自检 15/15
- v5.0-data：数据处理终版（13 阶段）
  - 68 表 / 90,601 行 · 文档块 1,961 + 明细摘要 1,847 = 向量 3,808
  - 图 20,514 节点 / 41,093 边 · 本体 v1.0（40 类型 / 39 关系）
  - 别名证据 8,477 条（编号 / 全名 / 索引实体 / 语义）
- 下一步：agent 层（意图分流 / 混合检索 / 引用回答 / 拒答）
