# -*- coding: utf-8 -*-
"""第一类优化：先意图分流，再走固定工具链，最后只调一次模型作答。

流程（最多 2 次模型调用）：
  1) planner：单次短调用，把问题判成 doc / metric / sql / table / entity 之一，产出工具参数；
  2) host 直接执行对应的那把 MCP 工具（不经模型往返）；
  3) answer：单次调用，只依据这份工具结果写最终回答。
判不出来（none）、工具报错、或任何一步失败 → 返回 None，交回原来的 Yuxi 多轮链路。
"""
from __future__ import annotations

import asyncio
import contextvars
import hashlib
import hmac
import json
import os
import re
import time
import urllib.request
import uuid
from pathlib import Path

HERE = Path(__file__).resolve().parent
PLATFORM_ROOT = HERE.parent
V5_ROOT = Path(os.environ.get("V5_ROOT", r"E:\项目\v5"))
MCP_URL = os.environ.get("V5_MCP_URL", "http://127.0.0.1:8771/mcp")

_CFG_CACHE: tuple[float, dict] | None = None
_SCHEMA_TEXT: str | None = None
_HISTORY: dict[tuple[str, str], list[dict]] = {}
_REQ_ID: contextvars.ContextVar[str] = contextvars.ContextVar("v5_req_id", default="")


def set_request_id(rid: str | None) -> None:
    """当前线程/协程的请求号：MCP 审计与日志用（X-V5-Request 头）。"""
    _REQ_ID.set(str(rid or ""))


def current_request_id() -> str:
    return _REQ_ID.get()

SEMANTIC_METRICS = (
    "contract_amount, contract_count, order_amount, order_count, invoice_amount, "
    "receipt_amount, receipt_count, receipt_overdue_rate, refund_amount, revenue_amount, "
    "gross_margin, headcount, budget_execution, budget_amount, api_requests, api_tokens, "
    "api_error_rate, gpu_utilization, gpu_card_hours, project_count, bug_count, customer_count"
)

_PLAN_SYSTEM = """你是 V5 数据助手的路由器。根据用户问题（和最近对话），选一条最省的一次性固定链路，只输出一个 JSON，不要解释、不要 markdown。
可选 scenario：
- doc：制度、SOP、会议纪要、事故复盘、合同条款、报告等文字材料 → 工具 v5_search，args {"query":"检索词","k":4}
- metric：白名单语义指标统计/排名/分布 → 工具 metric_query，args {"metric":"指标key","period":"期间","dimension":"分组维度(可不填)","filters":{}}
- sql：单条只读 PostgreSQL SELECT/WITH 能算出的统计/排名/明细/条件计数 → 工具 v5_sql，args {"sql":"一条 SELECT ..."}
- table：单表等值筛选明细或单列简单聚合 → 工具 table_query，args {"table":"表名","where":{},"columns":[],"group_by":[],"op":"","column":"","limit":20}
- entity：单个实体的事实/属性/关系/全量档案 → 工具 entity_facts，args {"name":"实体名或编号","what":"","full":true}
- none：闲聊、含糊、需要多轮探索或拿不准 → args {}
可用 metric key：__METRICS__。period 写法：2026、2026 Q3、2026-11、2026-01~2026-11。
优先一次就查全：指标题用 metric；普通统计/计数/明细/按月份或按状态拆用 sql；文档用 doc；实体用 entity。
数据库表结构（表名: 列名）：
__SCHEMA__"""

_ANSWER_SYSTEM = """你是 V5 数据助手。宿主已经为这个问题执行了一条固定只读查询，下面给出结果（JSON）。
只依据这份结果回答，不要调用工具、不要编造。
- 像同事聊天：先用一两句话说结论，必要的数字跟上就收住；
- 正文不写 SQL、表名、字段名、chunk_id、文件名或“数据来自某表”这类来源说明；
- 不要 Markdown 标题、加粗或表格；数据表由界面在右侧展示；
- 结果里查不到、为空或报错，就如实说 V5 数据里没有 / 查不到，并说明缺哪一块；
- 数字必须来自结果，不凭记忆补。"""


def _platform_env() -> dict:
    env: dict[str, str] = {}
    p = PLATFORM_ROOT / ".env"
    try:
        text = p.read_bytes().decode("utf-8-sig", errors="ignore")
    except Exception:  # noqa: BLE001
        return env
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        env[k.strip()] = v.strip().strip('"').strip("'")
    return env


def _planner_cfg() -> dict | None:
    """读砚台库里的默认模型（provider + model + base_url + api_key）。"""
    global _CFG_CACHE
    now = time.time()
    if _CFG_CACHE and now - _CFG_CACHE[0] < 120:
        return _CFG_CACHE[1]
    try:
        import psycopg2
        from psycopg2.extras import RealDictCursor

        env = _platform_env()
        conn = psycopg2.connect(
            dbname=env.get("YUXI_PG_DB", "yuxi"), user=env.get("POSTGRES_USER", "postgres"),
            password=env.get("POSTGRES_PASSWORD", ""), host=env.get("YUXI_PG_HOST", "127.0.0.1"),
            port=int(env.get("YUXI_POSTGRES_PORT", "5433")), connect_timeout=3,
        )
        try:
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute("select value::text as v from config_options where key='system_options'")
                row = cur.fetchone() or {}
                so = json.loads((row.get("v") or "{}"))
                spec = str(so.get("default_model") or "")
                if ":" not in spec:
                    return None
                pid, mid = spec.split(":", 1)
                cur.execute(
                    "select base_url, api_key from model_providers where provider_id=%s", (pid,)
                )
                prow = cur.fetchone() or {}
                base = str(prow.get("base_url") or "").rstrip("/")
                key = str(prow.get("api_key") or "")
                if not base or not key:
                    return None
                cfg = {"base_url": base, "api_key": key, "model": mid}
        finally:
            conn.close()
        _CFG_CACHE = (now, cfg)
        return cfg
    except Exception:  # noqa: BLE001
        return None


def _llm_ex(messages: list[dict], max_tokens: int = 1200, temperature: float = 0.1, timeout: float = 90) -> dict:
    """调默认模型，返回调用细节（给重试用）：ok/content/finish_reason/error/usage。失败不抛异常。"""
    cfg = _planner_cfg()
    if not cfg:
        return {"ok": False, "content": "", "finish_reason": "", "error": "no_model_config", "usage": {}}
    body = json.dumps({
        "model": cfg["model"], "messages": messages,
        "max_tokens": max_tokens, "temperature": temperature, "stream": False,
    }).encode("utf-8")
    req = urllib.request.Request(
        cfg["base_url"] + "/chat/completions", data=body,
        headers={"Authorization": "Bearer " + cfg["api_key"], "Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            data = json.loads(r.read().decode("utf-8", "replace"))
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "content": "", "finish_reason": "",
                "error": f"{type(e).__name__}: {e}"[:300], "usage": {}}
    choice = (data.get("choices") or [{}])[0] or {}
    content = str((choice.get("message") or {}).get("content") or "").strip()
    finish = str(choice.get("finish_reason") or "")
    usage = data.get("usage") or {}
    if not content:
        err = "empty_content" + (f"/finish={finish}" if finish else "")
        return {"ok": False, "content": "", "finish_reason": finish, "error": err, "usage": usage}
    return {"ok": True, "content": content, "finish_reason": finish, "error": "", "usage": usage}


def _llm(messages: list[dict], max_tokens: int = 1200, temperature: float = 0.1, timeout: float = 90) -> str:
    return _llm_ex(messages, max_tokens=max_tokens, temperature=temperature, timeout=timeout)["content"]


def _schema_text() -> str:
    global _SCHEMA_TEXT
    if _SCHEMA_TEXT is not None:
        return _SCHEMA_TEXT
    try:
        data = json.loads((V5_ROOT / "data" / "v5" / "schema" / "schema.json").read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        data = {}
    lines = []
    for t in sorted(data):
        ent = data.get(t) or {}
        cols = ent.get("columns") if isinstance(ent, dict) else {}
        if not isinstance(cols, dict):
            continue
        parts = []
        for c, info in cols.items():
            if c in ("created_at", "updated_at"):
                continue
            if isinstance(info, dict) and (info.get("distinct") or 99) <= 8:
                vals = []
                for v in (info.get("samples") or []):
                    v = str(v).strip()
                    if v and v not in vals:
                        vals.append(v)
                if vals:
                    parts.append(f"{c}({'|'.join(vals[:4])})")
                    continue
            parts.append(c)
        if parts:
            lines.append(f"{t}: {', '.join(parts)}")
    _SCHEMA_TEXT = "\n".join(lines)
    return _SCHEMA_TEXT


def _parse_json(text: str):
    s = (text or "").strip()
    if s.startswith("```"):
        s = re.sub(r"^```[a-zA-Z]*\s*", "", s)
        s = re.sub(r"\s*```$", "", s)
    try:
        return json.loads(s)
    except Exception:  # noqa: BLE001
        pass
    for open_ch, close_ch in (("{", "}"), ("[", "]")):
        i, j = s.find(open_ch), s.rfind(close_ch)
        if i >= 0 and j > i:
            try:
                return json.loads(s[i:j + 1])
            except Exception:  # noqa: BLE001
                pass
    return None


def _hist_text(uid: str, web_sid: str) -> str:
    h = _HISTORY.get((str(uid), str(web_sid))) or []
    lines = []
    for it in h[-2:]:
        lines.append(f"用户：{it['q']}\n助手：{it['a'][:300]}")
    return "\n".join(lines)


def _clean_plan(obj) -> dict | None:
    if not isinstance(obj, dict):
        return None
    sc = str(obj.get("scenario") or "").strip().lower()
    args = obj.get("args") if isinstance(obj.get("args"), dict) else {}
    if sc == "none":
        return None
    if sc == "doc":
        q = str(args.get("query") or "").strip()
        if not q:
            return None
        return {"scenario": "doc", "tool": "v5_search",
                "args": {"query": q, "k": 4, "mode": "grep"}}
    if sc == "metric":
        cl = {}
        for k in ("metric", "q", "period", "dimension", "filters", "limit"):
            if k in args and args.get(k) not in (None, ""):
                cl[k] = args[k]
        if not (cl.get("metric") or cl.get("q")):
            return None
        return {"scenario": "metric", "tool": "metric_query", "args": cl}
    if sc == "sql":
        sql = str(args.get("sql") or "").strip()
        if not sql or len(sql) > 6000 or not re.match(r"(?is)^(select|with)\b", sql):
            return None
        return {"scenario": "sql", "tool": "v5_sql", "args": {"sql": sql}}
    if sc == "table":
        table = str(args.get("table") or "").strip()
        if not re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", table):
            return None
        cl = {"table": table}
        for k in ("where", "columns", "group_by", "op", "column", "limit"):
            if k in args and args.get(k) not in (None, ""):
                cl[k] = args[k]
        if str(cl.get("op") or "").strip() and not str(cl.get("column") or "").strip():
            return None
        return {"scenario": "table", "tool": "table_query", "args": cl}
    if sc == "entity":
        name = str(args.get("name") or "").strip()
        if not name:
            return None
        cl = {"name": name}
        for k in ("what", "reverse", "full", "limit"):
            if k in args and args.get(k) not in (None, ""):
                cl[k] = args[k]
        return {"scenario": "entity", "tool": "entity_facts", "args": cl}
    return None


def plan(uid: str, question: str, web_sid: str) -> dict | None:
    hist = _hist_text(uid, web_sid)
    sys = _PLAN_SYSTEM.replace("__METRICS__", SEMANTIC_METRICS).replace("__SCHEMA__", _schema_text())
    user = (("最近对话：\n" + hist + "\n\n") if hist else "") + f"用户问题：{question}\n只输出 JSON。"
    raw = _llm([{"role": "system", "content": sys}, {"role": "user", "content": user}], max_tokens=700)
    return _clean_plan(_parse_json(raw))


def _mcp_headers(uid: str) -> dict:
    token = os.environ.get("V5_MCP_TOKEN", "").strip()
    if not token:
        token = (Path.home() / ".v5_mcp_token").read_text(encoding="utf-8").strip()
    secret = os.environ.get("V5_DELEGATION_SECRET", "").strip()
    if not secret:
        secret = (Path.home() / ".v5_delegation_secret").read_text(encoding="utf-8").strip()
    ts = str(int(time.time()))
    sig = hmac.new(secret.encode("utf-8"), f"{uid}:{ts}".encode("utf-8"), hashlib.sha256).hexdigest()
    out = {"X-V5-Token": token, "X-V5-User": str(uid), "X-V5-Timestamp": ts, "X-V5-Signature": sig}
    rid = _REQ_ID.get()
    if rid:
        out["X-V5-Request"] = rid
    return out


async def _mcp_call_async(tool: str, args: dict, uid: str, timeout: float = 90.0) -> str:
    import httpx2
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client

    async with httpx2.AsyncClient(headers=_mcp_headers(uid), timeout=timeout) as hc:
        async with streamable_http_client(MCP_URL, http_client=hc) as (r, w):
            async with ClientSession(r, w) as s:
                await s.initialize()
                out = await s.call_tool(tool, args)
                parts = []
                for c in (out.content or []):
                    t = getattr(c, "text", None)
                    if t:
                        parts.append(t)
                return "\n".join(parts)


def _mcp_call(tool: str, args: dict, uid: str, timeout: float = 90.0) -> str:
    """调 MCP 工具。连不上/超时/异常不再吞成 None，而是回一个带 error 的 JSON 串，
    让调用方（分段计划等）当工具错误处理/重规划，而不是误当成“空结果”。"""
    try:
        return asyncio.run(_mcp_call_async(tool, args, uid, timeout=timeout))
    except Exception as e:  # noqa: BLE001
        msg = f"MCP 工具调用失败（{type(e).__name__}）: {str(e)[:200]}"
        try:
            _log(f"mcp fail: {tool} {msg}")
        except Exception:  # noqa: BLE001
            pass
        return json.dumps({"error": msg}, ensure_ascii=False)


_PERM_MARKERS = ("没有权限", "无权", "权限不足", "未授权", "denied", "not_visible", "没有数据权限")


def _is_perm_error(err: str) -> bool:
    low = (err or "").lower()
    return any(m in low for m in _PERM_MARKERS)


def _perm_answer(err: str) -> str:
    """工具侧权限拒绝 → 一句明确的拒答（不包装成「没有数据」）。"""
    msg = (err or "").strip()
    head = msg.split("（")[0].strip() if "（" in msg else msg
    if len(head) > 160:
        head = head[:160] + "…"
    return f"当前账号没有权限查看这部分数据：{head}。需要的话请联系管理员开通对应权限。"


def _remember(uid: str, web_sid: str, question: str, ans: str, tool: str) -> None:
    key = (str(uid), str(web_sid))
    _HISTORY.setdefault(key, []).append({"q": question, "a": ans, "tool": tool})
    if len(_HISTORY[key]) > 6:
        _HISTORY[key] = _HISTORY[key][-6:]


def _compose(uid: str, question: str, web_sid: str, tool: str, args: dict, result_text: str) -> str:
    hist = _hist_text(uid, web_sid)
    user = (("最近对话：\n" + hist + "\n\n") if hist else "")
    user += f"用户问题：{question}\n\n宿主执行的查询：{tool}\n查询结果（JSON，最多截到 12000 字）：\n{result_text[:12000]}"
    return _llm([
        {"role": "system", "content": _ANSWER_SYSTEM},
        {"role": "user", "content": user},
    ], max_tokens=1200)


def _log(msg: str) -> None:
    try:
        p = HERE / "logs" / "scenario.log"
        with p.open("a", encoding="utf-8") as f:
            f.write(time.strftime("%H:%M:%S ") + msg[:400].replace("\n", " ") + "\n")
    except Exception:  # noqa: BLE001
        pass


def _items_of(calls: list[dict]) -> list[dict]:
    items: list[dict] = []
    for c in calls:
        cid = "scn-" + uuid.uuid4().hex[:10]
        items.append({"type": "function_call", "name": c["tool"],
                      "arguments": json.dumps(c["args"], ensure_ascii=False), "call_id": cid})
        items.append({"type": "function_call_output", "call_id": cid,
                      "output": [{"type": "input_text", "text": c["text"]}]})
    return items


def _err_of(parsed) -> str:
    if isinstance(parsed, dict) and parsed.get("error"):
        return str(parsed.get("error"))
    if isinstance(parsed, list) and parsed and isinstance(parsed[0], dict) and parsed[0].get("error"):
        return str(parsed[0].get("error"))
    return ""


def answer(uid: str, question: str, web_sid: str) -> dict | None:
    """尝试固定链路。成功返回 {"answer","turn_items","scenario","tool","args"}；失败返回 None 走原链路。"""
    try:
        p = plan(uid, question, web_sid)
        if not p:
            _log(f"miss plan: {question[:50]}")
            return None
        calls: list[dict] = []
        tool, args = p["tool"], p["args"]
        text = _mcp_call(tool, args, uid)
        if not text:
            _log(f"miss mcp empty: {tool} {question[:40]}")
            return None
        calls.append({"tool": tool, "args": args, "text": text})
        parsed = _parse_json(text)
        # doc 场景：先 grep 原文件；0 命中时再退一步走混合检索（同一次场景链路内完成）
        if p["scenario"] == "doc" and isinstance(parsed, list) and not parsed:
            hy_args = dict(args)
            hy_args["mode"] = "hybrid"
            hy_text = _mcp_call("v5_search", hy_args, uid)
            if hy_text:
                calls.append({"tool": "v5_search", "args": hy_args, "text": hy_text})
                text = hy_text
                parsed = _parse_json(hy_text)
        err_txt = _err_of(parsed)
        if err_txt:
            if _is_perm_error(err_txt):
                # 权限问题不回落：直接如实说清楚，不让用户等一轮多步兜底
                ans = _perm_answer(err_txt)
                _remember(uid, web_sid, question, ans, tool)
                _log(f"denied: {tool} {err_txt[:120]}")
                return {"answer": ans, "turn_items": _items_of(calls), "scenario": "denied",
                        "tool": tool, "args": args}
            _log(f"miss tool error: {tool} {err_txt[:120]}")
            return None
        ans = _compose(uid, question, web_sid, tool, args, text)
        if not ans:
            _log(f"miss compose empty: {tool}")
            return None
        _remember(uid, web_sid, question, ans, tool)
        return {"answer": ans, "turn_items": _items_of(calls), "scenario": p["scenario"],
                "tool": tool, "args": args}
    except Exception:  # noqa: BLE001
        return None
