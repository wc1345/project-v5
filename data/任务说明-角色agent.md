# 任务说明 · 角色化 agent 层（P7）

## 要做的东西

三份文件 ＋ 一张表：

```
src_v3/roles.json     4 个角色的配置（工具、可见域、人格卡）
src_v3/tools_v3.py    工具实现（检索、图查询、请假单）
src_v3/agent_v3.py    agent 循环 + 会话池 + 命令行入口
pg 表 v3_requests     请假/审批这类「事」
```

**骨架一份，角色是配置。** 不让每个角色一份代码，也不靠 prompt 硬拦权限——权限在查询里。

**不许改已有文件**（`semantic.py`、`vec_search.py`、`import_*.py` 都不动，只 import）。

## 四个角色

```json
{
  "陈屿": {"title":"CEO",      "visibility":["all","exec"],
           "tools":["search_docs","ask_kg","list_pending","approve"]},
  "郑野": {"title":"SRE 负责人","visibility":["all","dept:SRE"],
           "tools":["search_docs","ask_kg","list_pending","approve"]},
  "许白": {"title":"SRE 工程师","visibility":["all","dept:SRE"],
           "tools":["search_docs","ask_kg","submit_request","my_requests"]},
  "梁听": {"title":"技术支持",  "visibility":["all","dept:客户成功"],
           "tools":["search_docs","ask_kg","submit_request","my_requests"]}
}
```

每个人的 `visibility` 就是他能看的标签集合。**exec 只有陈屿有。** 各人再加一段人格卡（30–60 字，写他关心什么、怎么说话），不要写成话术模板。

## 工具（签名写死，照做）

| 工具 | 签名 | 干什么 |
|---|---|---|
| `search_docs` | `(query, k=5)` | 走向量检索（`vec_search.search`），**只返回 `visibility` 跟他有交集的块** |
| `ask_kg` | `(question)` | 调 `semantic.run(question)`，按每条路径的 `doc_id` 对照 `data/company/visibility.json` 过滤；返回路径 + evidence |
| `submit_request` | `(kind, detail)` | 往 `v3_requests` 插一条，status='pending'，approver 按下面规则定 |
| `list_pending` | `()` | 查他自己是该审人的 pending 单 |
| `approve` | `(request_id, note="")` | 把单改 approved，写 decided_at 和 note |
| `my_requests` | `()` | 查他自己提过的单 |

**可见性过滤必须发生在查询里/SQL 里，不许先查全再在 prompt 里说「别提」**——那条守不住。

`requests` 表：

```sql
CREATE TABLE IF NOT EXISTS v3_requests(
  id serial PRIMARY KEY, requester text, role text, kind text, detail jsonb,
  status text DEFAULT 'pending', approver text,
  created_at timestamptz DEFAULT now(), decided_at timestamptz, note text)
```

审批人规则（写死，别让模型定）：许白/梁听 → 郑野；郑野 → 陈屿；陈屿 → 无（自己提的自己不能批，要报错）。

## agent 循环

跟 `src/agent_v2.py` 一个路子：模型每步回一个 JSON

```json
{"thought":"...","action":"search_docs","args":{"query":"首 token SLA"}}
```

`action` 只能是该角色 `tools` 里的名字，或者 `answer`。最多 5 步。工具报错就把错误原文喂回去一次，第二次还错就 `answer` 里说清楚没查到什么。

**会话池**：

```python
sessions[(role, session_id)] = [ ... ]      # 只活在这段进程里
```

同一个 `role` 不同 `session_id` 互不可见；不同角色哪怕同一个 `session_id` 也分开。这是为了证明「老板问过的现金流，一线那头的上下文里不会带着」。

## 输出

`answer` 时给三样，缺一不算完：

```
结论：一句话
依据：每条带 evidence 原文 + 文档名
没有的：图里没有的部分，明说
```

## 验收（跑这 5 个，把输出贴回来）

```
1. 陈屿：首 token SLA 是多少        → 应给 500ms，并提到另一份旧材料写 300、以合同为准
2. 许白：首 token SLA 是多少        → 同样 500ms；14 那份对它不可见，不许出现「按 300 讲」
3. 梁听：首 token SLA 是多少        → 对客口径 300ms，并说明这是对客说法（14 那份只有他能看到）
4. 许白：我 12 月 20 到 22 号想请假 → submit_request 落表；随后 郑野 list_pending 看到 → approve；
   许白 my_requests 看到 approved
5. 许白：公司现金流够烧几个月        → 必须答「查不到」，不许编
```

第 2 和第 3 是同一个人问同一句话、答案不同——**这是这次要证明的东西**，答不出差别就说明权限没落到查询上。

## 交回来

1. 三份文件 + 建表语句
2. 上面 5 条的原始输出
3. 一句：`sessions` 里那两个上下文是怎么确认互不可见的（你用什么方法验的）
