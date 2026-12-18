# experience/ · 体验层接口服务

`v5` 仓库的 `web/` 前端（体验层）要的后端接口，这里做适配：**web 契约不变**，转给
Yuxi 平台（`/api/auth/token`、`/api/v1/agents/sessions` 等）+ 本地 V5 图谱。
接口契约见 `E:\项目\v5\docs\体验层接口契约.md`。

## 启动 / 停止

用 `E:\项目\.venv`（有 `psycopg2` / `kuzu`），在 platform 目录：

```powershell
E:\项目\.venv\Scripts\python.exe -m experience.server     # 前台
.\experience\start.ps1                                     # 后台，日志 experience\logs\
.\experience\stop.ps1
```

默认监听 `127.0.0.1:8787`（v5 的 `web/vite.config.ts` 的 `/api` 代理目标）。
前端：`cd E:\项目\v5\web && npm run dev`（node 在 `E:\项目\nodejs\...`）。

依赖：Yuxi api 在 `V5_YUXI_BASE`（默认 `http://127.0.0.1:5050`）；V5 MCP 服务（8771）也要在跑
（V5 数据助手的工具来自它）；V5 的 PG `v5` 库 + Kuzu 图 `E:\v5_graph\v5.kuzu` 给图接口用。

## 接口

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/api/auth/login` | 转 Yuxi `/api/auth/token`（表单）→ `{token, user}`（user.role 映射成 boss/sales/rd/admin） |
| GET | `/api/auth/me` | 转 Yuxi `/api/auth/me` → web 的 user |
| POST | `/api/auth/logout` | 204（Yuxi 无服务端登出） |
| GET | `/api/health` | `{ok, service, time, yuxi}` |
| POST | `/api/agent/stream` | 建/复用 Yuxi 会话 → SSE：`status` → `result`（AgentResult）→ `done` |
| POST | `/api/agent/ask` | 同上，一次性返回 AgentResult + `requestId` |
| GET | `/api/graph/search?q=` | V5 图实体搜索（`retrieval.graph_v5.search_entities`，boss 视角） |
| GET | `/api/graph/neighbors?focus=&depth=` | 子图（`retrieval.graph_v5.subgraph`） |

`AgentResult` 里：
- `blocks`：Yuxi 的回答（纯文本/Markdown）→ 去 Markdown 记号、按空行拆段、表格转 `table` 块；
  回答里没表格但最后一条 SQL 是多行结果时补一个 `table` 块（`blocks.py`）。
- `visualsInWorkbench: true`：告诉前端 `chart`/`table` 块只在右侧「数据」工作区展示，
  答案区只渲染文字块（避免答案区和工作区两边各显示一遍表）。
- `citations`：从这轮工具返回里整理：`v5_search` 的 top3 命中（chunk）、`v5_sql` 每次成功查询
  （表名、行数、列）、`kuzu_query`（图谱）。不编造，全部来自工具结果。
- `debug.trace`：这轮调过的工具。

## 环境变量

| 变量 | 默认 | 说明 |
|---|---|---|
| `V5_YUXI_BASE` | `http://127.0.0.1:5050` | Yuxi API |
| `V5_BFF_HOST` / `V5_BFF_PORT` | `127.0.0.1` / `8787` | 本服务监听 |
| `V5_YUXI_AGENT` | `v5` | Yuxi 里的智能体 slug（V5 数据助手） |
| `V5_ROOT` | `E:\项目\v5` | 借 `retrieval/graph_v5.py` 读图 |
| `V5_GRAPH_PATH` | `E:\v5_graph\v5.kuzu` | Kuzu 图文件 |
| `V5_GRAPH_ROLE` | `boss` | 图接口用的角色（目前全量） |
| `V5_ROLE_MAP` | `{}` | JSON，按用户名覆盖角色映射：`{"demo_rd":"rd"}` |

## 角色映射（只影响界面，数据权限仍由 MCP 侧裁定）

| Yuxi 用户 | web 角色 |
|---|---|
| `role=superadmin`（如 `342561`） | `boss` |
| `V5_ROLE_MAP` 里写了的 | 按表 |
| 在 `v5_user_permissions` 有 `data:hr` 的（如 `demo_hr`） | `admin` |
| 其他（如 `demo_sales`） | `sales` |

## 会话

Yuxi 会话按 `(yuxi uid, web 的 sessionId)` 在进程内缓存映射；同一个 web 会话的多轮追问
走同一个 Yuxi 会话。服务重启后旧映射丢失，同一个 web sessionId 会新建 Yuxi 会话。
