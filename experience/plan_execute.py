# -*- coding: utf-8 -*-
"""计划-执行循环（同一个主模型出计划，宿主执行，再让主模型作答）。

和之前的 scenario.py 不同：这里不用单独的“小模型/路由”，也不限定单条固定链路——
同一个 V5 数据助手模型第一步只输出 JSON 计划（1–4 个工具调用，参数自包含），
宿主把这几个调用按顺序执行完，再把全部结果交给同一个模型写最终回答。
计划执行有错（非权限类）允许重规划一次；权限拒绝直接回无权，不重试。
任何一步失败/解析不了 → 返回 None，回落砚台原来的多轮链路。
"""
from __future__ import annotations

import json
import threading
import time
import uuid
from pathlib import Path

from . import scenario as S

HERE = Path(__file__).resolve().parent
HIST_FILE = HERE / "state" / "plan_history.json"
_MAX_STEPS = 4
_HIST_LOCK = threading.Lock()
_HISTORY: dict[str, list[dict]] | None = None
_TOOLS_CACHE: tuple[float, list[dict]] | None = None


def _load_hist() -> dict[str, list[dict]]:
    global _HISTORY
    if _HISTORY is None:
        try:
            _HISTORY = json.loads(HIST_FILE.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            _HISTORY = {}
    return _HISTORY


def _hist_key(uid: str, sid: str) -> str:
    return f"{uid}::{sid}"


def _history(uid: str, sid: str) -> list[dict]:
    with _HIST_LOCK:
        return list(_load_hist().get(_hist_key(uid, sid)) or [])


def _remember(uid: str, sid: str, q: str, a: str) -> None:
    with _HIST_LOCK:
        h = _load_hist()
        key = _hist_key(uid, sid)
        arr = list(h.get(key) or [])
        arr.append({"q": q, "a": a})
        h[key] = arr[-6:]
        try:
            HIST_FILE.parent.mkdir(parents=True, exist_ok=True)
            HIST_FILE.write_text(json.dumps(h, ensure_ascii=False), encoding="utf-8")
        except Exception:  # noqa: BLE001
            pass


def _history_text(uid: str, sid: str) -> str:
    rows = _history(uid, sid)[-3:]
    return "\n".join(f"用户：{x.get('q','')}\n助手：{str(x.get('a',''))[:300]}" for x in rows)


def _user_identity(uid: str) -> str:
    """当前登录用户（姓名/uid/部门）——给计划用的 prompt 带上，免得「我的下属」我不知道我是谁。"""
    try:
        import psycopg2
        env = S._platform_env()
        conn = psycopg2.connect(
            dbname=env.get("YUXI_PG_DB", "yuxi"), user=env.get("POSTGRES_USER", "postgres"),
            password=env.get("POSTGRES_PASSWORD", ""), host=env.get("YUXI_PG_HOST", "127.0.0.1"),
            port=int(env.get("YUXI_POSTGRES_PORT", "5433")), connect_timeout=3,
        )
        try:
            with conn.cursor() as cur:
                cur.execute(
                    "select u.username, coalesce(d.name,''), u.role from users u "
                    "left join departments d on d.id=u.department_id where u.uid=%s",
                    (str(uid),),
                )
                row = cur.fetchone()
            if row:
                return f"{row[0]}（uid {uid}，部门 {row[1] or '未设置'}，平台角色 {row[2]}）"
        finally:
            conn.close()
    except Exception:  # noqa: BLE001
        pass
    return f"uid {uid}"


async def _list_tools_async(uid: str) -> list[dict]:
    import httpx2
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client

    async with httpx2.AsyncClient(headers=S._mcp_headers(uid), timeout=60) as hc:
        async with streamable_http_client(S.MCP_URL, http_client=hc) as (r, w):
            async with ClientSession(r, w) as s:
                await s.initialize()
                tl = await s.list_tools()
                return [
                    {"name": t.name, "description": t.description or "",
                     "args_schema": t.input_schema or {}}
                    for t in tl.tools
                ]


def _tools(uid: str) -> list[dict]:
    global _TOOLS_CACHE
    now = time.time()
    if _TOOLS_CACHE and now - _TOOLS_CACHE[0] < 120:
        return _TOOLS_CACHE[1]
    import asyncio
    try:
        tools = asyncio.run(_list_tools_async(uid))
    except Exception:  # noqa: BLE001
        return []
    _TOOLS_CACHE = (now, tools)
    return tools


def _plan_messages(uid: str, question: str, sid: str) -> list[dict]:
    import datetime
    tools = _tools(uid)
    tool_txt = json.dumps(tools, ensure_ascii=False)
    schema = S._schema_text()
    hist = _history_text(uid, sid)
    sys = (
        "你是 V5 数据助手的规划器（和答题的是同一个模型，不是另一个小模型）。"
        "你只负责把用户问题拆成可以一次性交给宿主执行的工具调用计划，不负责写最终回答。\n"
        "只输出一个 JSON 对象，不要 markdown、不要解释：\n"
        '  有工具调用：{"steps":[{"tool":"工具名","args":{...}}, ...]}\n'
        '  不需要工具（闲聊/拒答/澄清）：{"steps":[],"reply":"给用户的一句话"}\n'
        "规则：\n"
        "1) 最多 4 步；每个步骤的 args 必须完整、可独立执行（不能引用前面步骤的结果）。"
        "互不依赖的步骤会在同一计划里；需要依赖前一步结果的东西请合进一条 SQL（JOIN/子查询）里。\n"
        "2) 只查必需的：一条 SQL/一个工具能解决就别拆；不要为同一目标重复调用；能由已有结果加总/对照得出的数不要另查。"
        "问「最近/近期」至少含一条分月（或最近 3–6 个月）的趋势查询，别只给全年汇总；"
        "指标维度没把握（按部门/负责人等）优先用 v5_sql 直接算，别对多个指标连试同一个不支持的维度。\n"
        "3) 表名、字段名必须来自下方 schema；不要猜列名。制度/规则/条款/编号/原话优先 v5_search(mode='grep')；"
        "问「有哪些制度/制度清单」用 v5_search(mode='grep', query='文档编号')；概念问法用默认 hybrid。\n"
        "4) 权限由宿主按当前账号过滤；拿不到就如实回复没权限，不要换表硬凑。\n"
        "5) 只有含糊到无法判断要哪张表/哪个指标才 reply 澄清；时间/口径稍模糊（如「最近」「业绩」）不要反问——"
        "选合理默认（最近看近半年或本年度，业绩看合同额/回款/订单等，必要时多步），并在回答里说明口径。"
        "预测/主观评价/超出 V5 数据：steps=[] 并在 reply 说明做不到。\n"
        "6) 同一账号的可用工具、参数 schema（JSON）：\n" + tool_txt + "\n"
        "7) 当前日期：" + datetime.date.today().isoformat() + "；当前登录用户：" + _user_identity(uid) + "\n"
        "8) 数据库表结构（表名: 列名）：\n" + schema + "\n"
        "8b) employee.department / department.name 的取值：交付一部、交付二部、产品部、人事行政部、售前方案部、"
        "客户成功部、市场部、平台研发部、总经办、算法研究部、财务部、销售部\n"
        "9) 可用语义指标 key：" + S.SEMANTIC_METRICS
    )
    user = (("最近对话：\n" + hist + "\n\n") if hist else "") + f"用户问题：{question}\n只输出 JSON。"
    return [{"role": "system", "content": sys}, {"role": "user", "content": user}]


def _clean_plan(obj, valid_names: set[str]):
    if not isinstance(obj, dict):
        return None
    steps_in = obj.get("steps")
    if not isinstance(steps_in, list):
        return None
    steps, seen = [], set()
    for st in steps_in[:_MAX_STEPS]:
        if not isinstance(st, dict):
            continue
        name = str(st.get("tool") or "").strip()
        args = st.get("args")
        if name not in valid_names or not isinstance(args, dict):
            continue
        key = (name, json.dumps(args, ensure_ascii=False, sort_keys=True))
        if key in seen:
            continue
        seen.add(key)
        steps.append({"tool": name, "args": args})
    if steps:
        return {"kind": "steps", "steps": steps}
    reply = str(obj.get("reply") or "").strip()
    if reply:
        return {"kind": "reply", "reply": reply}
    return None


def _plan(uid: str, question: str, sid: str):
    tools = _tools(uid)
    valid = {t["name"] for t in tools}
    if not valid:
        return None
    msgs = _plan_messages(uid, question, sid)
    raw = S._llm(msgs, max_tokens=1200)
    return _clean_plan(S._parse_json(raw), valid), msgs, raw


def _error_of(text: str) -> str:
    obj = S._parse_json(text)
    if isinstance(obj, dict) and obj.get("error"):
        return str(obj.get("error"))
    if isinstance(obj, list) and obj and isinstance(obj[0], dict) and obj[0].get("error"):
        return str(obj[0].get("error"))
    return ""


def _items_of(executed: list[dict]) -> list[dict]:
    items: list[dict] = []
    for e in executed:
        cid = "pln-" + uuid.uuid4().hex[:10]
        items.append({"type": "function_call", "name": e["tool"],
                      "arguments": json.dumps(e["args"], ensure_ascii=False), "call_id": cid})
        items.append({"type": "function_call_output", "call_id": cid,
                      "output": [{"type": "input_text", "text": e["text"]}]})
    return items


_ANSWER_SYS = (
    "你是 V5 数据助手。宿主已经按计划执行了下面的只读工具调用，结果按步骤列出（每步含 tool/args/result JSON）。\n"
    "只依据这些结果回答用户，不要调用工具、不要编造。\n"
    "- 像同事聊天：先用一两句话说结论，必要的数字跟上就收住；\n"
    "- 正文不写 SQL、表名、字段名、chunk_id、文件名或来源说明；不写 Markdown 标题、加粗或表格；\n"
    "- 结果为空/报错/没有就如实说 V5 数据里没有或查不到，并说明缺哪一块；多条结果要综合，不重复说同一个数；\n"
    "- 问的是预测/推荐/主观评价而结果里没有：直接说 V5 数据里没有这项。"
)


def _compose(uid: str, question: str, sid: str, executed: list[dict]) -> str:
    hist = _history_text(uid, sid)
    lines = []
    for i, e in enumerate(executed, 1):
        lines.append(f"--- 步骤 {i}：{e['tool']} 参数 {json.dumps(e['args'], ensure_ascii=False)[:800]}")
        lines.append((e["text"] or "")[:8000])
    user = (("最近对话：\n" + hist + "\n\n") if hist else "")
    user += f"用户问题：{question}\n\n宿主执行的步骤与结果：\n" + "\n".join(lines)
    return S._llm([{"role": "system", "content": _ANSWER_SYS}, {"role": "user", "content": user}],
                  max_tokens=1200)


def run(uid: str, question: str, web_sid: str) -> dict | None:
    """计划-执行循环。成功返回 {"answer","turn_items","mode"}；失败返回 None 回落砚台。"""
    try:
        uid_s, sid_s = str(uid), str(web_sid)
        p1 = _plan(uid_s, question, sid_s)
        if not p1 or not p1[0]:
            return None
        plan1, plan_msgs, raw_plan = p1
        if plan1["kind"] == "reply":
            ans = plan1["reply"].strip()
            if not ans:
                return None
            _remember(uid_s, sid_s, question, ans)
            return {"answer": ans, "turn_items": [], "mode": "plan-execute-reply"}

        memo: dict[str, str] = {}
        executed: list[dict] = []

        def run_steps(steps: list[dict]):
            for st in steps:
                key = st["tool"] + "|" + json.dumps(st["args"], ensure_ascii=False, sort_keys=True)
                if key in memo:
                    continue
                text = S._mcp_call(st["tool"], st["args"], uid_s) or ""
                memo[key] = text
                executed.append({"tool": st["tool"], "args": st["args"], "text": text})

        run_steps(plan1["steps"])
        errors = [e for e in executed if _error_of(e["text"])]
        perm = [e for e in errors if S._is_perm_error(_error_of(e["text"]))]
        if perm:
            ans = S._perm_answer(_error_of(perm[0]["text"]))
            _remember(uid_s, sid_s, question, ans)
            return {"answer": ans, "turn_items": _items_of(executed),
                    "mode": "plan-execute-denied"}

        # 非权限错误（如维度不支持/SQL 写错）：把错误交给同一个模型重规划一次
        if errors:
            err_lines = []
            for e in errors[:3]:
                err_lines.append(f"- {e['tool']}({json.dumps(e['args'], ensure_ascii=False)[:300]}) → {_error_of(e['text'])[:400]}")
            ok_lines = [f"- {e['tool']} ok" for e in executed if not _error_of(e["text"])]
            follow = ("宿主执行结果：\n" + "\n".join(err_lines + ok_lines) +
                      "\n有步骤失败。请修正后重新输出完整计划 JSON（最多 4 步，可沿用已成功的步骤；"
                      "修不好就给 steps=[] 和 reply 说明）。只输出 JSON。")
            raw2 = S._llm(plan_msgs + [{"role": "assistant", "content": raw_plan},
                                       {"role": "user", "content": follow}], max_tokens=1200)
            parsed2 = _clean_plan(S._parse_json(raw2), {t["name"] for t in _tools(uid_s)})
            if parsed2 and parsed2["kind"] == "reply":
                ans = parsed2["reply"].strip()
                _remember(uid_s, sid_s, question, ans)
                return {"answer": ans, "turn_items": _items_of(executed), "mode": "plan-execute-reply"}
            if parsed2 and parsed2["kind"] == "steps":
                run_steps(parsed2["steps"])
                perm2 = [e for e in executed if S._is_perm_error(_error_of(e["text"]))]
                if perm2:
                    ans = S._perm_answer(_error_of(perm2[0]["text"]))
                    _remember(uid_s, sid_s, question, ans)
                    return {"answer": ans, "turn_items": _items_of(executed),
                            "mode": "plan-execute-denied"}

        ans = _compose(uid_s, question, sid_s, executed)
        if not ans:
            return None
        _remember(uid_s, sid_s, question, ans)
        return {"answer": ans, "turn_items": _items_of(executed), "mode": "plan-execute"}
    except Exception:  # noqa: BLE001
        return None
