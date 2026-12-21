# experience/ · 体验层接口服务

`v5` 仓库的 `web/` 前端（体验层）要的后端接口，这里做适配：**web 契约不变**，转给
砚台平台（`/api/auth/token`、`/api/v1/agents/sessions` 等）+ 本地 V5 图谱。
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

依赖：砚台 api 在 `V5_YUXI_BASE`（默认 `http://127.0.0.1:5050`，环境变量名沿用）；V5 MCP 服务（8771）也要在跑
（V5 数据助手的工具来自它）；V5 的 PG `v5` 库 + Kuzu 图 `E:\v5_graph\v5.kuzu` 给图接口用。

## 接口

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/api/auth/login` | 转砚台 `/api/auth/token`（表单）→ `{token, user}`（user.role 映射成 boss/sales/rd/admin） |
| GET | `/api/auth/me` | 转砚台 `/api/auth/me` → web 的 user |
| POST | `/api/auth/logout` | 204（砚台无服务端登出） |
| GET | `/api/health` | `{ok, service, time, yuxi}` |
| POST | `/api/agent/stream` | 建/复用砚台会话 → SSE：`status` → `result`（AgentResult）→ `done` |
| POST | `/api/agent/ask` | 同上，一次性返回 AgentResult + `requestId` |
| GET | `/api/graph/search?q=` | V5 图实体搜索（`retrieval.graph_v5.search_entities`，boss 视角） |
| GET | `/api/graph/neighbors?focus=&depth=` | 子图（`retrieval.graph_v5.subgraph`） |

`AgentResult` 里：
- `blocks`：砚台智能体的回答（纯文本/Markdown）→ 去 Markdown 记号、按空行拆段；
  右侧「数据」区用的 `chart` / `table` 块从**本轮所有成功的 `v5_sql` 结果**里挑最合适的一条
  （多行多列优先；不会被最后一条 1 行的核对 SQL 挡住）：分类列 + 数值列 → `chart`（时间列走
  line，其余 bar），同时给 `table` 明细；辅助列（`n`/`count`/`min_*`/`max_*`/`months`）不选作
  数值列，数值列优先名字像金额/比率的。表/图的 `refs` 指回对应的 `sql-N` 来源。
- `visualsInWorkbench: true`：`chart`/`table` 只在右侧「数据」工作区展示，答案区只渲染文字块。
- `citations`：本轮工具结果整理：`v5_search` 的 top3 命中（chunk）、`v5_sql` 每次成功查询
  （表名、行数、列）、`kuzu_query`（图谱）。不编造。没有数据表/图时，前两个来源挂在第一段
  的 `refs` 上（正文下的 [1][2] 引用 chip）。
- `graph`：本轮碰过实体/图（`resolve_entity` / `kuzu_*` / `describe(scope="graph")`）时，用
  `retrieval.graph_v5.subgraph()` 生成工作区「图谱」用的 `GraphData`（落点：lookup 的第一个
  实体 → cypher 的 `_key` → 回答里提到的实体名；depth=2）。普通统计题不带。
- `status`：5 态分类——权限类回答 → `denied`，查不到/没有 → `not_found`，反问 → `clarify`，
  有来源 → `verified`，其余 `analysis`。
- `scope`：从本轮 SQL 里能推出来的口径标签（`period`：SQL 里的年月字面量范围；`grain`：
  date_trunc/日期格式 → 月/日；`source`：V5 数据表 / V5 知识库），推不出就不给。
- `debug.trace`：这轮调过的工具。

## 环境变量

| 变量 | 默认 | 说明 |
|---|---|---|
| `V5_YUXI_BASE` | `http://127.0.0.1:5050` | 砚台 API（变量名沿用） |
| `V5_BFF_HOST` / `V5_BFF_PORT` | `127.0.0.1` / `8787` | 本服务监听 |
| `V5_YUXI_AGENT` | `v5` | 砚台里的智能体 slug（V5 数据助手） |
| `V5_ROOT` | `E:\项目\v5` | 借 `retrieval/graph_v5.py` 读图 |
| `V5_GRAPH_PATH` | `E:\v5_graph\v5.kuzu` | Kuzu 图文件 |
| `V5_GRAPH_ROLE` | `boss` | 图接口用的角色（目前全量） |
| `V5_ROLE_MAP` | `{}` | JSON，按用户名覆盖角色映射：`{"demo_rd":"rd"}` |
| `V5_BFF_STATE` | `experience/state/sessions.json` | 会话映射（uid + web sessionId → 砚台会话 id）持久化文件 |

## 角色映射（只影响界面，数据权限仍由 MCP 侧裁定）

| 砚台用户 | web 角色 |
|---|---|
| `role=superadmin`（如 `342561`） | `boss` |
| `V5_ROLE_MAP` 里写了的 | 按表 |
| 在 `v5_user_permissions` 有 `data:hr` 的（如 `demo_hr`） | `admin` |
| 其他（如 `demo_sales`） | `sales` |

## 会话

砚台会话按 `(yuxi uid, web 的 sessionId)` 映射，存在 `experience/state/sessions.json`
（gitignored，`V5_BFF_STATE` 可改）。同一个 web 会话的多轮追问走同一个砚台会话；
服务重启后映射还在（重启后同一 sessionId 继续追问实测能接上上下文）。砚台侧会话 404
时会自动丢掉旧映射重新建。

## 图接口

`/api/graph/search`、`/api/graph/neighbors` 要求 `Authorization: Bearer <token>`（先调砚台
`/api/auth/me` 验证），不带 token 401。还查我们的权限中间表（`v5_user_permissions` →
`v5_permission_scopes`）：没有任何 scope 的用户 403；有 scope 的按 `V5_GRAPH_ROLE`（默认
boss 全量）看图——图谱 40 类节点/39 种关系全是业务数据，没有 hr 专属类，`data:internal`
就是全量，销售本人行级范围不在这一层。

## 场景路由（试验，第一类优化）

`scenario.py` 在 `_run_yuxi_question` 开头先试一条固定链路（**默认关**，`V5_SCENARIO_ROUTE=1` 开启）：

1. 一次短模型调用判成 `doc / metric / sql / table / entity / none`，给出工具参数；
2. 宿主直接调对应的那一把 MCP 工具（不经模型来回）；
3. 一次模型调用只依据工具结果作答。

判不出、工具报错、回答为空 → 返回 `None`，照旧走砚台的多轮链路。成功时 `debug.mode = "scenario-<场景>"`。
权限拒绝（工具返回 denied / 没有权限 / 未授权）**不回落**：直接回一句当前账号没权限（`debug.mode="scenario-denied"`、status=denied），不会卡住也不会说成没数据。
多轮注意事项：场景链路自己的历史只在 `scenario._HISTORY`（进程内，按 uid + web sessionId，最多 6 条），
没写进砚台会话；同一会话里从场景转回砚台时，砚台看不到前几轮场景对话。

## 计划-执行循环（默认开，`V5_PLAN_EXECUTE=0` 关闭）

`plan_execute.py` 在 `_run_yuxi_question` 开头把原来「模型一步一调工具」的 ReAct 循环换成：

1. **同一个 V5 主模型**先出计划（不另起规划模型）：只输出 JSON `{"steps":[{"tool","args"},…]}`（≤4 步；不需要工具就 `{"steps":[],"reply":"…"}`）。计划里带当前用户姓名/部门、13 个工具 schema、表结构和可用指标。
2. **宿主按计划顺序直接执行**所有 MCP 工具（走同一 uid 的 HMAC 委托签名 + 权限），中间不再回模型。参数完全相同的步骤只执行一次。
3. 把全部结果交给同一个模型写最终回答（`debug.mode="plan-execute"`）。执行遇到非权限错误（如维度不支持/SQL 写错）允许模型重规划一次；遇到权限拒绝直接回「当前账号没有权限…」（`plan-execute-denied`），不重试。
4. 计划解析失败/模型空响应等任何异常 → 返回 `None`，回落砚台原有多轮链路（`yuxi-v5`）。
5. 多轮历史存 `state/plan_history.json`（uid + web sessionId，最近 6 条），不写进砚台会话；纯闲聊 `plan-execute-reply` 也记。

