# SSE 流式问答完成说明

日期：2026-12-13　目标：把方案 §8 的可选能力“流式输出”落到 `/ui`，同时不改变既有问答契约

## 1. 改动

### agent 层（`dsh/kg_agent_v2.py`）

- `ask(question, role, history, use_llm, on_event=None)` 新增 `on_event` 回调；
- `_run_actions(..., on_event=on_event)` 在每次工具调用前后推送事件；
- 事件用 `_emit` 包装，回调异常一律吞掉——流式订阅失败不能影响问答主链路。

### HTTP 层（`dsh/main.py`）

新增 `POST /api/agent/stream`（`text/event-stream`）：

- 与 `/api/agent/ask` 共用同一条 agent 链路：角色只认登录 token、答案仍只来自工具；
- agent 在后台线程跑，事件经 `queue.Queue` 转给同步生成器，边产生边下发；
- 客户端断开不影响已发生的查询；session 写入与审计在收尾时完成；
- 帧格式 `event: <type>` + `data: <完整 JSON>`，同一份数据可按事件名或 JSON 字段取用。

事件顺序（P1 起 data 分两段）：

| 事件 | 时机 | 载荷 |
|---|---|---|
| `route` | 意图解析完成 | `mode / types / named / entities` |
| `plan` | 工具链确定 | `plan / tools[]` |
| `step` | 每次工具调用前 | `tool / phase=start / args` |
| `tool` | 工具返回 | `tool / rows / ms / ok / note` |
| `answer` | **工具答案就绪、LLM 综合前** | `stage=tools / answer / answer_source / visualization / elapsed_ms` |
| `basis` | **工具阶段带引用**（可与 answer 同刻） | `stage=tools / evidence[] / citations[]` |
| `answer_update` | LLM 综合成功 | `stage=llm / answer / answer_source / elapsed_ms` |
| `data` | 最终答案（收尾） | `stage=final / answer / visualization / confidence / refused / denied / answer_source / synth / route / steps / elapsed_ms` |
| `basis` | 最终证据 | `stage=final / evidence[] / citations[]` |
| `done` | 收尾 | `trace / states / request_id / role / user / session_id / history_used` |

### 前端（`dsh/static/ui.html`）

- `streamAsk()`：`fetch` + `ReadableStream` 解析 SSE，拼接 `data/basis/done` 三段还原完整响应；
- **两段渲染**：`answer` 一到就出气泡（工具答案 + 引用卡片），`answer_update/data` 到达时用 `fillBot` 原地更新，
  不再等 LLM 综合；气泡上的“综合中…”pill 在最终帧后消失；
- typing 提示随事件更新（规划工具链 → 调用某工具 → 返回行数/耗时 → 装配答案）；
- 流式失败（旧代理、断流）自动回退 `/api/qa/ask`，保证答案不丢；
- 最终仍走原有 `pushBot`/`botHtml`（五段式 / 引用卡片 / 轨迹 / 模式徽标）。

## 2. 验收

`dsh/test_sse.py`（32 条，离线，不依赖服务）：

- agent 层：回调收到 `route/plan/step(start)/tool`，顺序正确，`tool` 带 `rows/ms/ok`，且不影响最终答案；
- 拆分层：mock 一个 0.25s 的 `synthesize`，断言 `answer(tools) → basis(tools) → answer_update(llm)`
  顺序正确、`answer` 比 `answer_update` 早 ≥0.2s、最终返回值用综合答案；
- HTTP 层：直接消费 `StreamingResponse`，帧以 `route` 开头、`done` 结尾，含 `step/tool`，`data` 有答案、`basis` 有引用、`done` 有 trace 与 request_id，角色只认参数；
- 拒绝路径（sales 问薪资）：`data` 段是拒绝，仍以 `done` 收尾；
- UI 含 `streamAsk / updateTyping / getReader / /api/agent/stream / answer_update / fillBot / synth_live`。

真实 HTTP 冒烟（起服务 + 流式读取，2026-12-14 实测）：

```
   53ms  route → plan → step
 1223ms  tool → step → tool
 1234ms  answer  stage=tools chars=1465
 1241ms  basis   stage=tools cites=10
 7291ms  data    stage=final src=tools     ← 本次 LLM 中转站超时，退回工具答案
 7292ms  basis   stage=final cites=10
 7293ms  done
```

全量回归：见 README（当前 **868/868**），SSE 32 条已登记。

## 3. 边界

- SSE 只替换传输方式，不改答案内容与证据口径；
- 暂不支持中途取消工具（断开后后台线程自然跑完，结果仍入审计）；
- LLM 综合成功时会再发 `answer_update`；失败/超时（如中转站无返回）时气泡保持工具答案，
  但 `data/basis/done` 仍要等综合超时（默认 6s）才收尾——首屏已不受影响；
- “逐字输出”属于后续独立改造，不在本次范围。
