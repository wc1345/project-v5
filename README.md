# 企业知识图谱问答 V4

V3 的公司数据上继续做的一版：多格式数据进图 + 向量，按角色可见性做问答，agent 层在上面加工具调用和答案评测。
2026-12-15 起项目转向 V5（见 https://github.com/wc1345/project-v5 ），V4 停在这里，留作后续复用——尤其是 agent 层与工具层。

## 目录

- `src_v4/`  V4 代码（数据管线 + 工具层 + agent 层 + 本地 web）
- `src_v3/`  V4 复用到的 V3 代码（`vec_search`、`extract_free`、`apply_ontology` 等）；V4 的 `pipeline.py` 直接调它们
- `src/`     V2 旧代码，已退休
- `data/`    数据与中间产物（V4 的主体在 `data/v4/`）
- `docs/`    设计、评测、过程记录

## agent 层（重点看这里）

| 文件 | 是什么 |
|---|---|
| `agent_v4.py` | 手写版 agent：两个工具、一个循环；每步对话累积在 `msgs` 里，到步数上限 force 一次强制作答；角色看不到哪些文档写进提示词 |
| `lc_agent.py` | LangChain 版 agent（PoC）：原生 function calling、步数上限、消息历史；与手写版并存，切换点只是 import 哪家的 `ask()` |
| `tools_v4.py` | 工具层：`search_docs` / `ask` / `ask_kg` / `describe` / `find_rows` / `aggregate` / `profile` / `compare` / `verify` / `assess`；agent 之外可单独跑、单独测 |
| `mcp_server.py` | HTTP MCP 服务（默认端口 8765，streamable-http）。身份走请求头 `X-Role`、不在工具参数里；一个服务管所有角色 |
| `mcp_client.py` | agent 用的同步 MCP 客户端（常驻连接 + 私有 event loop） |
| `web.py` + `web/` | 本地 demo 页面：选人 → 问问题 → 边查边显示（SSE），旁边看图 |
| `roles_v4.json` | 角色：可见性 tags + 工具白名单 + persona |
| `semantic_v4.py` | 语义计算层：问句 → 实体 + 意图 → 算出来的数 |
| `kg_v4.py` | 图查询：按 `raw_rel` 查、邻居/事实取值 |
| `rows_v4.py` | 表格行工具：`find_rows` 全量捞行、`aggregate` 按列聚合 |
| `search_v4.py` | 混合检索：字面锚点 + 向量，RRF 融合（`rerank="auto"` 按需精排） |
| `rerank.py` | cross-encoder 精排（bge-reranker-v2-m3，有卡用卡） |
| `eval_run_v4.py` | 答案级评测（只判「结论：」行、`must_not` 按分句看等三条沿用 V3） |
| `ambiguity_probe.py` | 分叉探测器：不调模型，只读数判断一题有几个候选 |

## 入口

```bash
python -m src_v4.mcp_server --port 8765          # MCP 服务（客户端带 X-Role 头）
python src_v4/web.py                             # 本地前端页面
python src_v4/agent_v4.py 陈屿 "…"               # 手写 agent
python src_v4/lc_agent.py 陈屿 "…"               # LangChain agent
```

环境：Python 3.12（`E:\项目\.venv`）、PostgreSQL（pgvector）存向量/原文、Neo4j 存图。模型权重路径与数据路径在脚本里写死为 `E:\项目\...`，换机器要改。

## 备注

- 数据是模拟数据，可直接换。
- 这份是 V4 的最终状态，包含 12-14 的未提交改动（`lc_agent.py`、语义计算、工具层、可见性修复等）。
