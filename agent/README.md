# V5 智能体层（第一阶段 + P2.1 + P2.2a + P2.2b + P2.2c-1 + P2.2c-2 + P2.2c-3a + P2.2c-3b + 第 3 步判断类工具）

沿用 V4 的角色卡 + MCP 工具 + 受控循环；第一阶段接文档和图谱问答，P2.1 加四类核心指标，P2.2a 给 boss 打开单表通用查询，P2.2b 增加毛利率、预算执行、API 用量/错误率、GPU 利用率，P2.2c-1 按角色表白名单开放通用查询并对 RD 的合同金额脱敏，P2.2c-2 接入个人销售账号和本人名下表格行级过滤，P2.2c-3a 开放个人销售本人的 Top 客户/合同状态指标，P2.2c-3b 补齐销售图谱/文档范围与本人经营金额；第 3 步接入 `verify` / `profile` / `compare` / `assess` 四个判断类工具，并把真实模型问答纳入 Playwright E2E。

## 进程

```powershell
cd D:\企业本体智能体\project-v5
.venv\Scripts\python.exe -m agent.mcp_server   # HTTP MCP 工具，127.0.0.1:8765
.venv\Scripts\python.exe -m agent.server       # 体验层 API，127.0.0.1:8787
```

`agent.server` 提供现有 `web/` 需要的 `/api/auth/*`、`/api/agent/*`、`/api/graph/*`；浏览器只带登录 token，服务端解析角色后才向 MCP 注入 `X-Role`。

## 结构

```text
agent/
  agent_v4.py       手写版循环（兜底）；V4 的 action/args、步数上限、答案形状
  lc_agent.py       LangChain 版循环（默认）
  mcp_server.py     工具服务：describe / search_docs / ask_kg / ask / find_rows / aggregate / verify / profile / compare / assess
  mcp_client.py     同步 MCP 客户端 + collector
  roles_v5.json     角色卡：boss / sales / admin / rd
  auth.py           PBKDF2 密码和 app_user 读取
  tools_v5.py       工具适配层
  answer_adapter.py V4 答案 → AgentResult
  server.py         体验层 API + token/角色映射
  collector.py      记录真实工具返回，供引用/trace 使用
retrieval/
  docs_v5.py        v5_chunks 混合检索（字面锚点 + 可选 bge-m3 向量 + RRF）
  graph_v5.py       Kuzu 实体、事实、子图、角色标签/字段过滤
  sales_scope.py    销售个人范围的统一归属（图谱/文档使用）
  metrics_v5.py     P2.1 指标语义层（安全参数化 SQL）
  judgment_v5.py    第 3 步判断类工具：profile / compare / assess / verify
  tables_v5.py      表格目录 + 单表只读 find_rows / aggregate（按角色 data_tables 白名单；RD 字段脱敏）
```

个人账号初始化：`.venv\Scripts\python.exe scripts\init_app_users.py`；销售示例 `sales_0096 / demo`，会话带 `employeeId=EMP-0096`。旧的 `boss / sales / rd / admin` 角色账号仍兼容。

## 角色与边界

- 当前登录账号：`boss / sales / admin / rd`，密码任意非空；`pm` 已删除。
- 文档：`v5_chunks.permission` 为 `hr` 的块只允许 `boss`、`admin`；其他角色不可见。
- 图谱：`roles_v5.json` 的 `graph_labels` 控制可见类，`redact_attributes` 控制字段脱敏（如 `rd` 看不到 `contract.total_amount`）。
- 通用表格：`data_tables` 控制各角色可查表（boss 全部 68 张、admin 14 张、rd 37 张、sales 空）；RD 的 `contract.total_amount` 同时从表格可查列里隐藏。
- 表格层 `sales` 已按个人账号的 `employee_id` 做本人名下过滤（contract/order/receipt/customer_followup/customer）；图谱/文档的本人范围还没做。
- 文档目前只有 `hr` 权限标记；合同正文中的字段级脱敏还未实现，属于数据层权限标记的待补项。
- 判断类工具：`profile` / `compare` 复用图谱可见性、销售个人范围与字段脱敏；`assess` / `verify` 复用表格白名单、字段脱敏、销售行级与指标角色门禁；权限不够的维度只标注限制，不返回受保护数值。
- 回答详略：在 V4 的 `结论/倾向/反向/依据/没有的` 基础上新增 `说明`（2—4 句、100—260 字），`answer_adapter` 投影为正文段落；结论保持 60 字标题，说明负责数字、对比、口径与限制，避免每次只回一行。
- 浏览器不能自己指定 `X-Role`；MCP 的 `X-Role` 只由 `agent.server` 注入。

## 真实模型 E2E

```powershell
cd web
npm run e2e:real      # 先用 V5_PYTHON 检查/拉起 MCP 8765 与 API 8787；Vite 5175 直连真实 API，跑 e2e-real/
npm run e2e:real:ui   # 服务已就绪时，只跑 Playwright 真实回归
```

真实回归覆盖：老板指标问答（ask + 来源 + 图表/表格）、`verify` 重算核验（状态“已核验”）、`assess`/`compare` 判断类工具链路、销售个人账号本人合同状态分布。依赖项目根 `.env` 的 LLM 配置与本地 `v5_chunks`，不会访问 mock。

## 运行配置

项目根 `.env`（gitignored）：

```text
LLM_BASE=...
LLM_API_KEY=...
LLM_MODEL=...
V5_GRAPH_PATH=v5_export/kuzu/v5.kuzu
V5_EMBED_MODEL_PATH=models/bge-m3
```

当前本机使用用户的中转站 DeepSeek，模型 `deepseek-v4.1-flash`。`lc_agent` 默认；LangChain/provider 出错时 `agent.server` 切回手写版。两套都只看到角色卡白名单里的工具（四个角色含 `ask` / `find_rows` / `aggregate` / `verify` / `profile` / `compare` / `assess`；个人 sales 的 `ask` 只开放本人 Top 客户/合同状态/经营金额，图谱和文档也按本人范围过滤，judgment 工具同样受本人范围与字段脱敏约束）。

向量召回用 `BAAI/bge-m3`：把模型放到 `models/bge-m3`（默认从 ModelScope/HuggingFace 获取，目录已 gitignore）；本机已放。目录缺失时 `search_docs` 自动退回字面锚点/关键词检索，`/api/health` 的 `vector_ready` 会显示 `false` 和原因。

`Kuzu` 在 Windows 上不能打开含中文的路径。`retrieval/graph_v5.py` 从项目根使用相对 ASCII 路径 `v5_export/kuzu/v5.kuzu`，不需要项目外的 `E:\v5_graph` 联结。

## 离线测试

```powershell
.venv\Scripts\python.exe -m unittest discover -s agent/tests -v
```

测试覆盖四角色映射、文档/图谱权限、字段脱敏、答案投影和引用核验，P2.1 指标意图、角色门禁、表格/图表投影与重复 ask 去重，P2.2a 通用表格角色门禁和投影，P2.2b 新指标意图与角色门禁，P2.2c-1 角色表白名单与 RD 字段脱敏，P2.2c-2 PBKDF2 个人账号和销售白名单/绑定要求，P2.2c-3a sales 指标角色门禁和缺 employeeId 拒绝，P2.2c-3b 图谱共享类/空文档范围门禁，以及第 3 步 verify 数值解析/容差与列匹配、判断类工具角色接线、提示词同步、profile/compare/verify 投影；不需要启动 LLM。

## 当前限制

- `ask` 当前 9 类指标：分产品线营收、Top 客户、在职人数、合同状态、毛利率、预算执行、API 用量/错误率、GPU 利用率、销售本人经营金额；boss 全部，admin 可用在职人数/预算执行，rd 可用 API/GPU，个人 sales 只可查本人 Top 客户/合同状态/经营金额；
- `find_rows` / `aggregate` 按角色 `data_tables` 开放（admin 14 张、rd 37 张、sales 5 张本人表），仅单表等值筛选、单列 count/sum/avg/min/max 和最多两字段分组；不写 SQL、不跨表、不算比率；
- 个人销售的图谱按本人合同/订单/发票/回款/客户/线索等归属过滤，共享目录类按角色可见；文档范围为 SOP + 本人合同文档 + 本人客户实体命中文档，旧 sales 账号只看 SOP；
- `verify` / `profile` / `compare` / `assess` 已接入：verify 按表列聚合或指标重算并比对说法数字（`ok` + 两边数值；表列模式支持等值 where）；profile 为实体一跳档案按关系分组；compare 为多实体同维度横向对照；assess 为单实体跨表可计算维度（只给数不下结论）；权限沿用图谱/表格/指标三重边界；
- 个人账号当前只覆盖销售部员工（`sales_<工号数字>`）；boss/admin/rd 仍是旧角色账号，图谱/文档未接销售本人行级；
- SSE 不推模型思考内容，只推固定中文状态、最终 `AgentResult` 和 `done`；不推 `ui` 分片，由体验层本地 composer 渲染 OpenUI。
