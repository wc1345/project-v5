# -*- coding: utf-8 -*-
"""计划-执行循环（同一个主模型出计划，宿主执行，再让主模型作答）。

和之前的 scenario.py 不同：这里不用单独的“小模型/路由”，也不限定单条固定链路——
同一个 V5 数据助手模型先输出 JSON 计划（每段 1–4 个工具调用，参数自包含），
宿主把这几个调用按顺序执行完，再把结果交回同一个模型。
**分段**：最多 _MAX_ROUNDS 段；模型可以在第一段只做探查（看表/字段/口径/样例值），
把 more 设为 true，宿主执行完把结果回给它，它再据此出下一段计划；说 done 后宿主统一作答。
计划执行有错（非权限类）允许在下一段修一次；权限拒绝直接回无权，不重试。
规划调用失败（空响应/超时/被截断/不是合法 JSON）先原地重试，最多重试 _PLAN_RETRIES 次；
都不成才返回 None，回落砚台原来的多轮链路。
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
import uuid
from pathlib import Path

from . import scenario as S

HERE = Path(__file__).resolve().parent
HIST_FILE = HERE / "state" / "plan_history.json"
_STATE_DIR = HERE / "state" / "plan_runs"   # 未跑完/已跑完的分段检查点（每个 request_id 一个文件）
_STATE_LOCK = threading.Lock()
_LOG_FILE = HERE / "logs" / "plan_execute.log"
_MAX_STEPS = 4
_MAX_ROUNDS = 3              # 分段上限：探查 → 计算 → 补查/核对
_PLAN_RETRIES = 3            # 规划失败后原地重试的次数（首发 1 次 + 重试 3 次，共最多 4 次模型调用）
_PLAN_DEADLINE = 150.0       # 规划阶段总时限（秒），到点就不再发起新的重试
_PLAN_MAX_TOKENS = 2400        # 规划也在吃 reasoning token：1200 经常光想不说（content 空、finish=length）
_PLAN_MAX_TOKENS_RETRY = 3600  # 被 max_tokens 截断后放宽到这一档
_COMPOSE_MAX_TOKENS = 3000
_COMPOSE_MAX_TOKENS_RETRY = 4000
_HIST_LOCK = threading.Lock()
_HISTORY: dict[str, list[dict]] | None = None
_TOOLS_CACHE: tuple[float, list[dict]] | None = None


def _log(msg: str) -> None:
    try:
        _LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
        with _LOG_FILE.open("a", encoding="utf-8") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + str(msg)[:600].replace("\n", " ") + "\n")
    except Exception:  # noqa: BLE001
        pass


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
            tmp = HIST_FILE.with_name(HIST_FILE.name + f".{os.getpid()}.{threading.get_ident()}.tmp")
            tmp.write_text(json.dumps(h, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, HIST_FILE)      # 原子替换：写到一半被杀不会把历史写成半截 JSON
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
    last_err = ""
    for attempt in range(1, 4):  # 取工具列表失败（MCP 刚重启/短暂超时）重试最多 3 次
        try:
            tools = asyncio.run(_list_tools_async(uid))
            if tools:
                _TOOLS_CACHE = (now, tools)
                return tools
            last_err = "empty_tools"
        except Exception as e:  # noqa: BLE001
            last_err = f"{type(e).__name__}: {str(e)[:160]}"
        if attempt < 3:
            _log(f"list_tools retry {attempt}: {last_err}")
            time.sleep(0.5 * attempt)
    _log(f"list_tools fail (3 次): {last_err}")
    return []


def _plan_messages(uid: str, question: str, sid: str) -> list[dict]:
    import datetime
    tools = _tools(uid)
    tool_txt = json.dumps(tools, ensure_ascii=False)
    schema = S._schema_text()
    hist = _history_text(uid, sid)
    sys = (
        "你是 V5 数据助手的规划器（和答题的是同一个模型，不是另一个小模型）。"
        "你负责分段把用户问题拆成交给宿主执行的工具计划，不负责写最终回答。\n"
        "只输出一个 JSON 对象，不要 markdown、不要解释：\n"
        '  有工具调用：{"steps":[{"tool":"工具名","args":{...}}, ...], "more": false, "hint": ""}\n'
        '  不需要工具（闲聊/拒答/澄清）：{"steps":[],"reply":"给用户的一句话"}\n'
        "分段规则：每段最多 4 步，段内每个步骤的 args 必须完整、可独立执行（不能引用同段前面步骤的结果）。"
        "复杂问题可以分段：第一段先做最少量的探查（describe 看字段、metric_query/describe 看指标和取值、grep 看文档），"
        "把 more 设为 true，并在 hint 用一句话写明下一段要确认什么；宿主执行完会把结果送回来，你再据此规划下一段。"
        "最多 3 段；能一段查完的就不要分段（more=false 或省略）。不要为了省事把不确定的列名/口径硬写进一条大 SQL。\n"
        "规则：\n"
        "1) 每段最多 4 步；互不依赖的步骤放同段。确实要引用前一步结果的，放到下一段（more=true），"
        "不要硬塞进一条 SQL；同一段内能一条 SQL/一个工具解决的不要拆。\n"
        "2) 只查必需的：不要为同一目标重复调用；能由已有结果加总/对照得出的数不要另查。"
        "问「最近/近期」至少含一条分月（或最近 3–6 个月）的趋势查询，别只给全年汇总；"
        "指标维度没把握（按部门/负责人等）优先用 v5_sql 直接算，别对多个指标连试同一个不支持的维度。\n"
        "3) 表名、字段名必须来自下方 schema；不要猜列名。制度/规则/条款/编号/原话优先 v5_search(mode='grep')；"
        "问「有哪些制度/制度清单」用 v5_search(mode='grep', query='文档编号')；概念问法用默认 hybrid。\n"
        "3b) 数据域：默认 dataset='synthetic'（拟造的 V5 演示公司）。真实企业的制度规范、"
        "组织架构/人员名单存在 dataset='real'（docx 文档，没有 SQL 表/指标）——问真实企业/真实数据时，"
        "v5_search（以及 describe 文档清单）传 dataset='real'；别把两家的资料混着答，也不要默认去查 real。\n"
        "4) 权限由宿主按当前账号过滤；拿不到就如实回复没权限，不要换表硬凑。\n"
        "5) 只有含糊到无法判断要哪张表/哪个指标才 reply 澄清；时间/口径稍模糊（如「最近」「业绩」）不要反问——"
        "选合理默认（最近看近半年或本年度，业绩看合同额/回款/订单等，必要时分段多步），并在回答里说明口径。"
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


def _clean_plan(obj, valid_names: set[str], allow_done: bool = False):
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
        return {"kind": "steps", "steps": steps, "more": bool(obj.get("more")),
                "hint": str(obj.get("hint") or "").strip()[:300]}
    if allow_done and obj.get("done") is True:
        return {"kind": "done"}
    reply = str(obj.get("reply") or "").strip()
    if reply:
        return {"kind": "reply", "reply": reply}
    return None


def _invalid_reason(obj, valid_names: set[str], allow_done: bool = False) -> str:
    """说明计划为什么不合格（写进重试提示和日志）。只在 _clean_plan 返回 None 后调用。"""
    if obj is None:
        return "输出不是合法 JSON"
    if not isinstance(obj, dict):
        return "顶层不是 JSON 对象"
    steps = obj.get("steps")
    if not isinstance(steps, list):
        return "缺少 steps 数组"
    if not steps:
        if obj.get("done") is True and not allow_done:
            return "第一段不能只有 done：不需要工具就直接给 reply，要查就给 steps"
        return "steps 为空且没有 reply"
    problems = []
    for st in steps[:_MAX_STEPS]:
        if not isinstance(st, dict):
            problems.append("步骤不是对象")
            continue
        name = str(st.get("tool") or "").strip()
        if name not in valid_names:
            problems.append(f"未知工具 {name or '(空)'}")
        elif not isinstance(st.get("args"), dict):
            problems.append(f"{name} 的 args 不是对象")
    return "步骤全部无效：" + "；".join(problems[:3]) if problems else "计划格式不合格"


_PLAN_FORMS = ('{"steps":[{"tool":"工具名","args":{...}}],"more":false,"hint":""}'
               ' 或 {"steps":[],"done":true} 或 {"steps":[],"reply":"..."}')


def _plan(uid: str, question: str, sid: str, base_msgs: list[dict] | None = None,
          allow_done: bool = False):
    """出计划：规划调用失败（空响应/超时/被截断/不是合法 JSON）后原地重试，
    最多重试 _PLAN_RETRIES 次，且受 _PLAN_DEADLINE 总时限约束；全失败才返回 None 回落砚台。
    base_msgs：续段的起点消息（含上一段结果）；不传就用首段 _plan_messages。
    allow_done：续段允许 {"steps":[],"done":true} 表示查够了。
    返回 (plan, msgs, raw)；失败返回 None。"""
    tools = _tools(uid)
    valid = {t["name"] for t in tools}
    if not valid:
        _log("plan fail: 拿不到工具列表（MCP 8771 未起或鉴权失败）")
        return None
    msgs = list(base_msgs) if base_msgs is not None else _plan_messages(uid, question, sid)
    max_tokens = _PLAN_MAX_TOKENS
    deadline = time.monotonic() + _PLAN_DEADLINE
    last_err = ""
    total = 1 + _PLAN_RETRIES
    for attempt in range(1, total + 1):
        remaining = deadline - time.monotonic()
        if remaining < 3:
            _log(f"plan stop: 规划总时限 {_PLAN_DEADLINE:.0f}s 用完（第 {attempt}/{total} 次之前）；最后一次：{last_err}")
            break
        t0 = time.monotonic()
        resp = S._llm_ex(msgs, max_tokens=max_tokens,
                         temperature=0.1 if attempt == 1 else 0.3,
                         timeout=min(90.0, remaining))
        cost = time.monotonic() - t0
        content = str(resp.get("content") or "")
        finish = str(resp.get("finish_reason") or "")
        if content:
            parsed_obj = S._parse_json(content)
            plan = _clean_plan(parsed_obj, valid, allow_done=allow_done)
            if plan:
                if attempt > 1:
                    _log(f"plan ok: 第 {attempt}/{total} 次成功（{cost:.1f}s；上次错：{last_err}）")
                return plan, msgs, content
            last_err = _invalid_reason(parsed_obj, valid, allow_done=allow_done)
        else:
            last_err = str(resp.get("error") or "empty_content")
            if finish and "finish" not in last_err:
                last_err += f"/finish={finish}"
        # 被截断：下一次放宽 max_tokens
        if finish == "length":
            max_tokens = _PLAN_MAX_TOKENS_RETRY
        if attempt >= total:
            break
        _log(f"plan retry {attempt}/{_PLAN_RETRIES}: {last_err}（{cost:.1f}s，finish={finish or '-'}）")
        if content:
            if finish == "length":
                nudge = ("上一次输出被截断了（finish_reason=length），JSON 不完整。"
                         "请精简 SQL 或参数后重新输出一个完整合法的 JSON 对象，不要解释。")
            else:
                nudge = ("上一次输出不合格：" + last_err + "。"
                         "请只输出一个合法 JSON 对象，不要解释、不要 markdown：" + _PLAN_FORMS + "。")
            msgs = msgs + [{"role": "assistant", "content": content[:2000]},
                           {"role": "user", "content": nudge}]
        else:
            if finish == "length":
                nudge = ("上一次输出被截断了（finish_reason=length），没有返回完整内容。"
                         "请精简 SQL 或参数后重新输出一个完整合法的 JSON 对象，不要解释。")
            else:
                nudge = (f"上一次调用没有返回内容（{last_err}）。"
                         "请重新输出计划 JSON，只输出一个 JSON 对象。")
            msgs = msgs + [{"role": "user", "content": nudge}]
        time.sleep(min(1.0 + attempt, 3.0))
    _log(f"plan fail: 重试 {_PLAN_RETRIES} 次都没成（最后：{last_err}），回落砚台；q={(question or '')[:60]}")
    return None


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
    msgs = [{"role": "system", "content": _ANSWER_SYS}, {"role": "user", "content": user}]
    # 作答也吃 reasoning token：复杂结果下 1200 会光想不说（content 空、finish=length）。
    # 初始 3000；失败（空内容/被截断）放宽到 4000 再试一次，不直接回落砚台。
    max_tokens = _COMPOSE_MAX_TOKENS
    for attempt in range(1, 3):
        resp = S._llm_ex(msgs, max_tokens=max_tokens, temperature=0.1 if attempt == 1 else 0.2)
        content = str(resp.get("content") or "").strip()
        if content:
            return content
        fin = str(resp.get("finish_reason") or "")
        _log(f"compose retry {attempt}: {resp.get('error') or 'empty'} finish={fin or '-'}（上下文 {len(user)} 字）")
        if fin == "length":
            max_tokens = _COMPOSE_MAX_TOKENS_RETRY
        time.sleep(0.5)
    return ""


def _stage_feedback(new_exec: list[dict], skipped: list[dict], hint: str, rounds_left: int) -> str:
    """上一段的执行结果摘要 + 下一段计划要求（续段 prompt）。"""
    lines: list[str] = []
    if hint:
        lines.append(f"你上一段的备注：{hint}")
    for i, e in enumerate(new_exec, 1):
        arg_txt = json.dumps(e["args"], ensure_ascii=False)[:300]
        err = _error_of(e["text"])
        if err:
            lines.append(f"{i}) {e['tool']} 参数 {arg_txt} → ERROR：{err[:400]}")
        else:
            txt = (e["text"] or "").replace("\n", " ")[:1800]
            lines.append(f"{i}) {e['tool']} 参数 {arg_txt} → 结果：{txt}")
    for st in skipped[:3]:
        lines.append(f"- 重复步骤已跳过（结果在前文）：{st['tool']} {json.dumps(st['args'], ensure_ascii=False)[:200]}")
    if not lines:
        lines.append("本段没有执行任何步骤。")
    lines.append("")
    lines.append(f"上面是上一段的执行结果。请决定下一段（还能再规划最多 {rounds_left} 段，每段最多 {_MAX_STEPS} 步）：")
    lines.append('- 还要查：只输出 JSON {"steps":[{"tool":"工具名","args":{...}}, ...], "more": false, "hint": ""}；'
                 "参数可以直接用上面结果里出现的真实值、列名、表名。若执行后还需要再看结果才能定下一步，"
                 "把 more 设为 true 并在 hint 写一句。")
    lines.append('- 已经够回答：只输出 {"steps":[],"done":true}。')
    lines.append("不要写最终回答，宿主会在最后统一作答。只输出一个 JSON 对象。")
    return "\n".join(lines)


def _state_path(request_id: str) -> Path:
    safe = re.sub(r"[^A-Za-z0-9_.-]", "_", str(request_id))[:120] or "r"
    return _STATE_DIR / f"{safe}.json"


def _save_state(request_id: str, st: dict) -> None:
    """原子写：先写 .tmp 再 os.replace；中途被杀不会留半截 JSON。"""
    st["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    with _STATE_LOCK:
        try:
            _STATE_DIR.mkdir(parents=True, exist_ok=True)
            p = _state_path(request_id)
            tmp = p.with_name(p.name + f".{os.getpid()}.{threading.get_ident()}.tmp")
            tmp.write_text(json.dumps(st, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, p)
        except Exception as e:  # noqa: BLE001
            _log(f"plan state save fail {request_id}: {type(e).__name__}: {e}")


def _load_state(request_id: str) -> dict | None:
    p = _state_path(request_id)
    try:
        return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None
    except Exception:  # noqa: BLE001
        return None


def _prune_states(days: int = 7) -> None:
    try:
        cut = time.time() - days * 86400
        for f in _STATE_DIR.glob("*.json"):
            if f.stat().st_mtime < cut:
                f.unlink()
    except Exception:  # noqa: BLE001
        pass


def _step_key(st: dict) -> str:
    return st["tool"] + "|" + json.dumps(st["args"], ensure_ascii=False, sort_keys=True)


def run(uid: str, question: str, web_sid: str, request_id: str | None = None) -> dict | None:
    """计划-执行循环（分段版 + 检查点）。最多 _MAX_ROUNDS 段：每段执行完把结果交回同一个模型，
    它再决定下一段查什么，说 done 后宿主统一作答。成功返回 {"answer","turn_items","mode"}；失败返回 None 回落砚台。

    request_id 是这一整个请求的 id（experience 层生成）。同一个 request_id 再次进来：
      - 上次已跑完（status=done）→ 直接返回上次结果，不再重复查；
      - 上次跑到一半（status=running，进程被杀）→ 从检查点接着跑：已执行过的步骤直接复用
        （memo 按 tool+args 重建，不重调工具），从 phase（plan/exec/compose）接着走。
    每执行完一个步骤就把状态原子写进 state/plan_runs/<request_id>.json。
    """
    rid = str(request_id or ("plan-" + uuid.uuid4().hex[:12]))
    st = None
    try:
        t0 = time.monotonic()
        uid_s, sid_s = str(uid), str(web_sid)
        st = _load_state(rid)
        if (st and st.get("status") == "done" and st.get("result")
                and st.get("uid") == uid_s and st.get("question") == question):
            _log(f"plan exec resume: {rid} 已完成，直接返回缓存结果")
            return st["result"]
        if (st and st.get("status") == "running" and st.get("uid") == uid_s
                and st.get("question") == question):
            _log(f"plan exec resume: {rid} 从检查点续跑（phase={st.get('phase')} rounds={st.get('rounds')} "
                 f"steps={len(st.get('executed') or [])}）")
        else:
            _prune_states()
            st = {"request_id": rid, "uid": uid_s, "sid": sid_s, "question": question,
                  "status": "running", "phase": "plan", "rounds": 0,
                  "executed": [], "pending": None, "next_base": None, "result": None,
                  "started_at": time.strftime("%Y-%m-%d %H:%M:%S")}
            _save_state(rid, st)

        executed: list[dict] = st["executed"]
        memo: dict[str, str] = {_step_key(e): e["text"] for e in executed}

        def save() -> None:
            _save_state(rid, st)

        def finish(result: dict) -> dict:
            st["status"] = "done"
            st["result"] = result
            save()
            return result

        while True:
            phase = st.get("phase") or "plan"
            rounds = int(st.get("rounds") or 0)

            if phase == "plan":
                if rounds == 0:
                    p = _plan(uid_s, question, sid_s)
                else:
                    base = st.get("next_base")
                    if not base:
                        st["phase"] = "compose"; save(); continue
                    p = _plan(uid_s, question, sid_s, base_msgs=base, allow_done=True)
                if not p or not p[0]:
                    if rounds == 0:
                        st["status"] = "failed"; save()
                        return None
                    _log(f"staged: 第 {rounds + 1} 段规划失败，按已有结果作答")
                    st["phase"] = "compose"; st["pending"] = None; save(); continue
                plan, plan_msgs, raw_plan = p
                if plan["kind"] == "reply":
                    if rounds == 0:
                        ans = plan["reply"].strip()
                        if not ans:
                            st["status"] = "failed"; save(); return None
                        _remember(uid_s, sid_s, question, ans)
                        return finish({"answer": ans, "turn_items": [], "mode": "plan-execute-reply"})
                    _log(f"staged: 第 {rounds + 1} 段返回 reply，按已有结果作答：{plan['reply'][:60]}")
                    st["phase"] = "compose"; st["pending"] = None; save(); continue
                if plan["kind"] == "done":
                    st["phase"] = "compose"; st["pending"] = None; save(); continue
                # kind == steps：这一段已定计划、待执行
                st["rounds"] = rounds + 1
                st["pending"] = {"plan": plan, "plan_msgs": plan_msgs, "raw_plan": raw_plan,
                                 "exec_from": len(executed)}
                st["phase"] = "exec"; st["next_base"] = None
                save()
                continue

            if phase == "exec":
                pend = st.get("pending") or {}
                plan = pend.get("plan") or {}
                plan_msgs = pend.get("plan_msgs") or []
                raw_plan = pend.get("raw_plan") or ""
                exec_from = int(pend.get("exec_from") or 0)

                skipped = []
                for stp in plan.get("steps") or []:
                    key = _step_key(stp)
                    if key in memo:
                        skipped.append(stp)
                        continue
                    text = S._mcp_call(stp["tool"], stp["args"], uid_s) or ""
                    memo[key] = text
                    executed.append({"tool": stp["tool"], "args": stp["args"], "text": text})
                    save()                      # 每执行完一步就落盘：段内被杀也不重跑这一步
                new_exec = executed[exec_from:]
                errors = [e for e in new_exec if _error_of(e["text"])]
                perm = [e for e in errors if S._is_perm_error(_error_of(e["text"]))]
                _log(f"stage {rounds}: steps={len(new_exec)} skipped={len(skipped)} errors={len(errors)} "
                     f"more={bool(plan.get('more'))} hint={(plan.get('hint') or '')[:60]}")
                if perm:
                    ans = S._perm_answer(_error_of(perm[0]["text"]))
                    _remember(uid_s, sid_s, question, ans)
                    return finish({"answer": ans, "turn_items": _items_of(executed),
                                   "mode": "plan-execute-denied"})

                # 模型说还要下一段（more），或本段有非权限错误要在下一段修：续段；到顶了就按已有结果作答
                more = bool(plan.get("more")) or bool(errors)
                if not more or rounds >= _MAX_ROUNDS:
                    if rounds >= _MAX_ROUNDS and more:
                        _log(f"staged stop: 到第 {_MAX_ROUNDS} 段上限仍要更多（{(plan.get('hint') or '')[:60]}），按已有结果作答")
                    st["phase"] = "compose"; st["pending"] = None; save(); continue

                follow = _stage_feedback(new_exec, skipped, plan.get("hint") or "", _MAX_ROUNDS - rounds)
                st["next_base"] = plan_msgs + [
                    {"role": "assistant", "content": raw_plan},
                    {"role": "user", "content": follow},
                ]
                st["pending"] = None
                st["phase"] = "plan"
                save()
                continue

            # phase == "compose"：按已有结果统一作答
            ans = _compose(uid_s, question, sid_s, executed)
            if not ans:
                _log(f"compose fail: 空答案，回落砚台；rounds={rounds} steps={len(executed)} q={(question or '')[:60]}")
                st["status"] = "failed"; save()
                return None
            _remember(uid_s, sid_s, question, ans)
            mode = "plan-execute" if rounds <= 1 else f"plan-execute-stage{rounds}"
            _log(f"ok {mode}: rounds={rounds} steps={len(executed)} {time.monotonic() - t0:.1f}s q={(question or '')[:50]}")
            return finish({"answer": ans, "turn_items": _items_of(executed), "mode": mode})
    except Exception as e:  # noqa: BLE001
        _log(f"plan-execute error: {type(e).__name__}: {e}；回落砚台")
        try:
            if isinstance(st, dict) and st.get("status") == "running":
                st["status"] = "failed"
                _save_state(rid, st)
        except Exception:  # noqa: BLE001
            pass
        return None
