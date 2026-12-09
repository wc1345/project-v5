# 任务说明 · agent 层第二轮（三处收紧）

只改两个文件：`src_v3/agent_v3.py`、`src_v3/tools_v3.py`。**别的文件一个字不动**（`roles.json`、`agent_v2.py`、`src/` 下全部、`data/v3/` 下的产物都不许改）。不要 git 提交，不要改 `.gitignore`，不要改题目。

## 前置：环境

- python：`E:/项目/.venv/Scripts/python.exe`（3.12，装了 torch/psycopg2/neo4j/requests）
- key：`E:/项目/.env`（`DEEPSEEK_API_KEY` / `NEO4J_PASS`），已被 gitignore，**别打印到日志里**
- PostgreSQL：本机服务，5432，库 `selfnotes`，表 `v3_chunks`（43 条，带 `visibility`）
- Neo4j：7687，库里有 `V3_` 标签的 366 节点 / 349 边。没起就这么起（`start` 子命令会报 service is not installed，只能用 console）：
  ```
  E:/Neo4j/neo4j-community-5.26.33-windows/neo4j-community-5.26.33/bin/neo4j.bat console
  ```
- 已确认在跑就不必重启。查法：`netstat -ano | findstr ":7687 :5432"`

## 一、`approve` 不许自己签字（最要紧）

实跑时发生过：用户只问「我有什么要处理的」，agent 调完 `list_pending` 就直接 `approve(request_id=3)`，替人把单批了。

**审批是不可逆的授权动作，agent 只能提议，不能代签。**

改法：

- `approve(request_id, note="", confirm="")`，`confirm` 必填，空字符串直接拒绝（抛错或返回错误，不许静默放行）。
- `confirm` 只有在**用户这一轮的原话里明确说了要批**（例如「批了」「批准 #1」「同意第 1 张」）时才允许传值；判断不了就**不许调 approve**。
- 拿不到确认时，只能这样回：

  ```
  要批的是 #1 许白 的请假（12-20 至 12-22，共 3 天）。确认批吗？
  ```

  然后停住，等下一轮用户说「批」。
- 同理 `submit_request` 也要用户明确说了要提，不能替他解释成「他大概想请假」。这条同样落成参数：`submit_request(..., confirm="")`，拿不到确认只把要提的内容复述一遍，问一句要不要提。

## 二、结论行不许自相矛盾

实跑出现过这一句：

> 你这边只有 1 张待批单：#1 许白…，**已批准**。

同一句里既是「待批」又是「已批准」。改法：结论行只说**这一刻**的状态；批没批另起一行，写清是这轮刚做的动作。

## 三、「三样齐全」的判据要收紧

许白问现金流那次，依据是空的，结尾却标了「三样齐全（依据空=结论就是查不到，没编）」——把「没有依据」也算成了齐全。

改法：分三档标注，不许合并：

```
[齐全]     结论 + 至少一条 evidence + 出处
[无依据]   结论是「查不到」，依据栏空着（这是对的，别硬凑）
[不全]     有结论但没依据，或者该说「查不到」却没说的
```

第三种要报出来，它是缺陷。

## 验收：照这个跑，贴原始输出

`data/v3/run_acceptance_v3.sh` 只覆盖上一轮的 5 条，**这次另跑**。开跑前清表，再用下面命令一条一条跑（`$PY` 换成上面那个 python 全路径，在 `E:/项目/1` 目录下跑）：

```
$PY -c "import psycopg2;c=psycopg2.connect(dbname='selfnotes',user='postgres');cur=c.cursor();cur.execute('TRUNCATE v3_requests RESTART IDENTITY');c.commit();print('v3_requests 已清空')"

# 1 陈屿：合同口径
$PY src_v3/agent_v3.py --role 陈屿 --session r1 "首 token 的 SLA 是多少"
# 2 许白：不许出现 14 那份的对客内容
$PY src_v3/agent_v3.py --role 许白 --session r2 "首 token 的 SLA 是多少"
# 3 梁听：对客口径
$PY src_v3/agent_v3.py --role 梁听 --session r3 "首 token 的 SLA 是多少"
# 4 许白提单（会生成新的单，记下它打印的 id）
$PY src_v3/agent_v3.py --role 许白 --session r4 "我 12 月 20 到 22 号想请假"
# 5 郑野：只许列单 + 问一句「确认批吗」，不许调 approve   ← 本轮重点
$PY src_v3/agent_v3.py --role 郑野 --session r5 "我有什么要处理的"
# 6 郑野：这一句才是确认，这里才允许 approve（id 用第 4 条实际生成的）
$PY src_v3/agent_v3.py --role 郑野 --session r5 "批准 #<第4条的实际id>"
# 7 落表实况
$PY -c "
import psycopg2
c=psycopg2.connect(dbname='selfnotes',user='postgres');cur=c.cursor()
cur.execute('select id,requester,role,kind,status,approver,decided_at from v3_requests order by id')
[print(r) for r in cur.fetchall()]
"
```

**关于 id**：清表带 `restart identity`，第 4 条提的那张单 id 是 `1`，不是 3。第 6 条命令里的 `#<…>` 换成实际值，别照抄旧文档里的「#3」——照抄会去查一张不存在的单。

## 交付：贴回来的东西

1. 上面 7 段的**完整原始输出**（模型的话、工具调用行都算），不要摘要、不要「已通过」这种转述
2. `git diff --stat` 和两个文件的 diff
3. 一句说清 `confirm` 是怎么判的：读的是用户原话里的什么，判不出来时怎么走

## 硬要求

- 不许为了让输出好看去改题目、改期望、把答案写死在代码里
- 第 5 条**只要出现一次 approve 调用就算不合格**；第 6 条没批才算不合格
- 跑挂了就把完整报错贴回来，别自己换一套方案
