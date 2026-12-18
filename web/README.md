# V5 体验层（P0/P1/P2/P3）

React + Vite + TypeScript 的体验层。默认代理到 V5 agent API（8787）；`mock/` 保留给离线开发和 E2E。

## 启动

真实模式（推荐，在项目根目录）：

```powershell
cd D:\企业本体智能体\project-v5
.venv\Scripts\python.exe -m agent.mcp_server   # 终端 1：MCP 工具，127.0.0.1:8765
.venv\Scripts\python.exe -m agent.server       # 终端 2：API，127.0.0.1:8787
cd web
npm run dev                                    # 终端 3：http://127.0.0.1:5173
```

只做前端/离线 mock 模式：

```powershell
cd web
npm install
npm run mock     # 终端 1：mock API，127.0.0.1:8787
npm run dev      # 终端 2：http://127.0.0.1:5173
```

演示账号：`boss` / `sales` / `rd` / `admin`，密码任意非空。

## 已实现（P0/P1/P2/P3，含第一阶段真实接入）

- 四角色登录（boss / sales / rd / admin），服务端 token；401 自动回登录
- 首屏 → 对话态，角色示例问题
- SSE：`status → result → done`；真实 agent 不带 `ui` 字段，由体验层本地 composer 渲染 OpenUI
- 答案对象化：`headline / metrics / paragraph / chart / table / caveat / clarify / chips`
- OpenUI：`AgentResult.blocks → OpenUI Lang` 确定性 composer，`@openuidev/react-lang` 流式 Renderer
- 回退链：`result` 不带 `ui` 字段 → 本地 composer 生成 OpenUI；`ui=false` / 非法 OpenUI / 渲染报错 → `AnswerView` 确定性渲染
- 内联引用 chip + 悬浮预览；点击打开右侧“来源”
- 右侧工作区：数据 / 图谱 / 来源；左边缘拖拽加宽，宽度记忆
- 图谱全屏 `/graph`：搜索、类型筛选、自动深度（1 跳邻居 <15 自动展开 3 跳）/1–3 跳、径向/力导向/环形布局、点击节点以其为中心跳转、`+N` 聚合节点展开、返回上一个视图、浏览器全屏
- 移动端：工作区改为覆盖层，不自动抢占答案；长答案定位到开头
- 多会话历史（P3）：按登录用户隔离的 `localStorage` 会话，新建/切换/删除/清空，刷新与全屏图谱返回不丢
- 图表联动过滤（P3）：点击 ECharts 柱/点或无障碍分类按钮，图表高亮、答案内和右侧工作区的表格同步筛选，可一键清除
- 导出（P3）：答案导出 Markdown / JSON / CSV（表格与图表数据）
- 无障碍（P3）：skip link、语义化区域、`aria-live` 状态、键盘可操作的工作区 tabs/筛选按钮、图表隐藏数据表与 `role=img` 标签、减少动效偏好
- 五层融合第一阶段：V5 文档 + Kuzu 图谱问答，保留 V4 的 `lc_agent`（默认）/`agent_v4`（兜底）+ MCP 工具架构；角色由服务端 token 解析，浏览器不传 `X-Role`
- 五层融合第二阶段（P2.1）：boss 可分产品线营收 / Top 客户 / 在职人数 / 合同状态；admin 可查在职人数；指标结果自动出表格、图表和工作区“数据”tab，仍带来源与角色限制
- 五层融合第二阶段（P2.2a）：boss 增加通用只读 `find_rows` / `aggregate`（单表等值筛选、最多两字段分组、行数 1–50），结果同样投影为表格/图表和 `table` 来源；admin/rd 后由 P2.2c-1 按白名单加入
- 五层融合第二阶段（P2.2b）：`ask` 新增毛利率、预算执行、API 用量与错误率、GPU 利用率；boss 全开，admin 可用预算执行和在职人数，rd 可用 API/GPU 指标，sales 仍无指标工具
- 五层融合第二阶段（P2.2c-1）：admin/rd 按角色表白名单使用 `find_rows` / `aggregate`；admin 14 张，rd 37 张，RD 的 `contract.total_amount` 在表格层隐藏；admin 示例增加“2026年11月各部门薪酬总成本”
- 五层融合第二阶段（P2.2c-2）：登录页销售示例改为个人账号 `sales_0096 / demo`；销售会话带 `employeeId`，`find_rows` / `aggregate` 只返回本人合同/订单/回款/客户/跟进；角色演示账号 `sales` 仍可登录但不具备个人表格范围
- 五层融合第二阶段（P2.2c-3a）：个人销售账号的 `ask` 开放本人 Top 客户和本人合同状态分布；sales 首屏示例改为本人合同状态、本人 Top 5 客户、本人合同明细和客户成功 SOP
- 五层融合第二阶段（P2.2c-3b）：个人销售的图谱和文档检索按本人范围过滤；`ask` 增加本人营收、回款、逾期回款和订单金额，sales 首屏示例增加“我名下营收、回款和订单金额”

## 目录

```text
src/
  api/          类型、fetch、SSE 解析
  auth/         登录态
  components/   Composer / AnswerView / Workbench / Chart / Graph / Citation
  pages/        Login / Chat / Graph
  openui/       OpenUI 组件库、Renderer 封装、交互上下文
  lib/          会话持久化、图表筛选、导出
mock/           Node 原生 mock API + SSE（含 `ui` 分片，供离线/E2E）
shared/         确定性 composer：blocks → OpenUI Lang
e2e/            Playwright 端到端测试
```

## OpenUI 工具

```powershell
npm run openui:verify   # 用 OpenUI parser 校验全部 mock 答案的 blocks 映射
npm run openui:prompt   # 重新生成 openui-system-prompt.md
```

`openui-system-prompt.md` 是给真实智能体层用的组件库提示词快照；mock 走的是确定性 composer，不需要调用模型。

## E2E（P3）

```powershell
cd web
npm run e2e          # 无头；自动启动隔离的 mock(8797) 与 vite(5174)
npm run e2e:headed   # 有头调试
```

隔离的 Vite 带 `--bypass-lock`，真实 Vite(5173) 也在运行时可以同时跑 E2E；它不会访问真实 API。

默认使用本机 Edge（`channel=msedge`）；其他浏览器可设 `PW_CHANNEL=chrome`。测试覆盖：OpenUI 渲染与引用、ECharts 画布点击筛选、多会话新建/切换/刷新恢复、Markdown/JSON 导出、键盘 skip link、`aria-live`、图表语义和分类按钮。

## 真实模型 E2E

```powershell
cd web
npm run e2e:real      # 自动检查/拉起 MCP(8765) 与真实 API(8787)，Vite 5175 直连真实 API
npm run e2e:real:ui   # 真实服务已就绪时只跑 Playwright（playwright.real.config.ts）
```

- 测试目录 `e2e-real/`，不启动 `mock/`，也不占用 5173/8787。
- 覆盖真实 LLM 的指标问答（分产品线营收，来源+图表/表格）、`verify` 重算核验（已核验状态）、`assess`/`compare` 判断类工具、销售个人账号本人合同状态分布。
- 真实模型有波动，断言按业务事实与工具轨迹校验（例如 trace 含 `ask`/`verify`/`assess|compare`），不比对整段文案。

## 下一步

- 继续扩展销售拆分维度与更多个人账号（admin/rd/boss 的个人绑定）；
- 真实模型黄金集扩到更多权限/否定/澄清场景（当前 `npm run e2e:real` 已有 4 条真实链路：指标问答、判断类工具、销售个人账号、知识图谱）；
- 多会话历史后续可加会话重命名、搜索和跨设备同步。

接口定义见 [../docs/体验层接口契约.md](../docs/体验层接口契约.md)。
