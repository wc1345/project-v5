# OpenUI 接入说明（P2 已接入）

`AgentResult.blocks` 仍是唯一内容协议，OpenUI 只替换“答案体”的渲染方式；登录、工作区、图谱全屏、SSE 外壳都不变。

## 为什么不让 OpenUI 直接生成数字

OpenUI 负责“用哪些组件、怎么排版、文案怎么说”，不负责事实。数字、引用、权限状态必须来自 `AgentResult`：

- `headline / metrics / table / chart` 的数值来自工具结果；
- `citation` 只能引用 `citations[]` 里的 id；
- `status=denied` 时不生成图表；
- 生成结果必须通过 `blocks` schema 校验，失败回退 `AnswerView`。

## 当前链路

```text
AgentResult.blocks
  ├─ 确定性 composer ──> OpenUI Lang ──> SSE ui 事件 ──> Renderer ──> 组件库
  ├─ result 不带 ui 字段 ──> 前端本地 composer ──> Renderer ──> 组件库
  └─ ui=false / 解析或渲染失败 ─────────────────────────────────────> AnswerView
```

- 组件白名单：`AnswerLayout`、`Headline`、`Metrics`、`Paragraph`、`ChartBlock`、`TableBlock`、`Caveat`、`Clarify`、`Chips`
- `library.tsx`：Zod props + 组件渲染；组件复用 `AnswerView.renderBlock` 的 DOM 结构和样式
- `context.tsx`：引用点击 / 追问回调，引用数据来自 `result.citations`
- `OpenUIAnswer.tsx`：包住 `AnswerView` 外壳，只替换 `.answer-body`；错误时回退默认 blocks
- `shared/compose-openui.mjs`：blocks → OpenUI Lang，纯确定性、无模型调用
- `openui-system-prompt.md`：组件库生成的提示词快照，供真实智能体层使用

## 流式顺序

```text
status → result(ui=true) → ui(root 行) → ui(每个块一行)* → ui(done=true) → done
```

`root` 先到，OpenUI 先出容器；子块到一行渲染一行。`result` 已经包含最终事实，`ui` 不携带第二份答案，不会出现内容覆盖。

## 依赖

```bash
npm install @openuidev/react-lang zod
```

`@openuidev/react-lang` 的 peer `react-native` / `@modelcontextprotocol/sdk` 是可选 peer，不需要安装。开发模式下 OpenUI 默认会从 CDN 拉 DevTools，`disableDevtools.ts` 已关闭该自动挂载；生产构建会死代码消除。

## 验收

- 同一份 `AgentResult` 在 `AnswerView` 和 OpenUI 渲染器下数字、引用、状态一致；
- 非法 OpenUI Lang、未知组件、越权字段自动回退；
- 移动端和右侧工作区拖拽不因流式渲染抖动。
