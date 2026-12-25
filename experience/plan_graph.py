# -*- coding: utf-8 -*-
"""V5 计划-执行引擎（LangGraph StateGraph 版）。

模型先出 JSON 计划 → 宿主在 exec_one 节点直接调 MCP → 分段/核数/作答；
状态由 PostgresSaver 落盘（v5_langgraph 库），同一 requestId 被杀后可从节点断点续跑；
连不上 PG 退回 InMemorySaver。（classic 手写版 plan_execute.py 2026-12-23 已移到
room/backup/classic-plan_execute-20261223/，不在项目里。）
"""
from __future__ import annotations

import contextvars
import json
import os
import re
import threading
import time
import uuid
from decimal import Decimal
from pathlib import Path

from typing import Any, TypedDict

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph

from . import scenario as S

HERE = Path(__file__).resolve().parent
HIST_FILE = HERE / "state" / "plan_history.json"
_LOG_FILE = HERE / "logs" / "plan_graph.log"
_MAX_STEPS = 4
_MAX_ROUNDS = 3              # 分段上限：探查 → 计算 → 补查/核对
_PLAN_RETRIES = 3            # 规划失败后原地重试的次数（首发 1 次 + 重试 3 次，共最多 4 次模型调用）
_PLAN_DEADLINE = 150.0       # 规划阶段总时限（秒），到点就不再发起新的重试
_RUN_DEADLINE = float(os.environ.get("V5_RUN_DEADLINE", "180"))  # 整个请求的硬时限（秒），含规划/执行/作答
_PLAN_MAX_TOKENS = 2400        # 规划也在吃 reasoning token：1200 经常光想不说（content 空、finish=length）
_PLAN_MAX_TOKENS_RETRY = 3600  # 被 max_tokens 截断后放宽到这一档
_COMPOSE_MAX_TOKENS = 3000
_COMPOSE_MAX_TOKENS_RETRY = 4000
# ---- 本地动作工具（不走 MCP，宿主直接调 experience 里的审批/流程函数）----
_ACTION_TOOLS = [
    {"name": "approval_create_draft",
     "description": "生成一张申请单草稿（按制度办事用，不提交）。args: {kind, title, fields:{...}, basis:[{chunkId,quote}], amount, steps:[{approver_emp, role_label, basis:{chunkId,quote}}]}",
     "args_schema": {"type": "object", "properties": {
         "kind": {"type": "string"}, "title": {"type": "string"},
         "fields": {"type": "object"}, "basis": {"type": "array"},
         "amount": {"type": "number"}, "steps": {"type": "array"}}}},
    {"name": "approval_submit",
     "description": "提交已生成的申请单草稿（只有用户明确说确认提交/提交时才调）",
     "args_schema": {"type": "object", "properties": {"id": {"type": "string"}}, "required": ["id"]}},
    {"name": "approval_update_draft",
     "description": "更新本人草稿的字段（用户补充/修改申请信息时用，不提交）。args: {id, fields:{...}, amount?}",
     "args_schema": {"type": "object", "properties": {
         "id": {"type": "string"}, "fields": {"type": "object"},
         "amount": {"type": "number"}}, "required": ["id"]}},
    {"name": "approval_list",
     "description": "查自己提交的申请单列表（box=mine 默认；可带 status 筛 draft/submitted/…）",
     "args_schema": {"type": "object", "properties": {"box": {"type": "string"}, "status": {"type": "string"}}}},
    {"name": "file_list",
     "description": "列出当前账号用户文件库里的文件（用户上传/发来的文档，只列本人的 active 文件）",
     "args_schema": {"type": "object", "properties": {}, "required": []}},
    {"name": "file_delete",
     "description": "删除当前账号用户文件库里的一份文件（按 file_id 或文件名；匹配多份会返回候选）",
     "args_schema": {"type": "object", "properties": {"file_id": {"type": "string"}, "name": {"type": "string"}}}},
    {"name": "a2a_list",
     "description": "看 agent 之间的任务：box=inbox（发给我的，默认）/ outbox（我发出去的）；可带 status 筛",
     "args_schema": {"type": "object", "properties": {"box": {"type": "string"}, "status": {"type": "string"}}}},
    {"name": "a2a_send",
     "description": "给另一个账号的 agent 发一条任务（走库表留痕，对方不会立刻回）：to_uid（真实账号 uid）、intent（delegate.task|info.request）、title、payload",
     "args_schema": {"type": "object", "properties": {"to_uid": {"type": "string"}, "intent": {"type": "string"},
       "title": {"type": "string"}, "payload": {"type": "object"}}, "required": ["to_uid", "title"]}},
    {"name": "a2a_reply",
     "description": "处理发给我的 a2a 任务：task_id、action（accept|done|reject）、result（对象或一句话）",
     "args_schema": {"type": "object", "properties": {"task_id": {"type": "integer"}, "action": {"type": "string"},
       "result": {"type": "object"}}, "required": ["task_id"]}},
]
_ACTION_NAMES = {t["name"] for t in _ACTION_TOOLS}


def _local_action(tool: str, args: dict, uid: str) -> str:
    """本地动作工具（不是 MCP）：审批草稿 / 提交 / 列表。返回 JSON 文本，跟 MCP 工具结果一个形状。"""
    try:
        from . import approval as APV
        if tool == "approval_create_draft":
            return json.dumps(APV.create_draft(uid, args or {}), ensure_ascii=False)
        if tool == "approval_submit":
            return json.dumps(APV.submit(uid, str((args or {}).get("id") or "")), ensure_ascii=False)
        if tool == "approval_update_draft":
            aid = str((args or {}).get("id") or "").strip()
            if not aid:
                return json.dumps({"error": "approval_update_draft 需要 id"}, ensure_ascii=False)
            body = {"fields": (args or {}).get("fields") if isinstance((args or {}).get("fields"), dict) else {}}
            if "amount" in (args or {}):
                body["amount"] = (args or {}).get("amount")
            return json.dumps(APV.update_draft(uid, aid, body), ensure_ascii=False)
        if tool == "approval_list":
            res = APV.list_requests(uid, str((args or {}).get("box") or "mine"), is_boss=False)
            st = str((args or {}).get("status") or "").strip()
            if st and isinstance(res.get("items"), list):
                res["items"] = [x for x in res["items"] if x.get("status") == st]
            return json.dumps(res, ensure_ascii=False)
        from . import user_files as UF
        if tool == "file_list":
            return json.dumps(UF.list_files(uid), ensure_ascii=False)
        if tool == "file_delete":
            return json.dumps(UF.delete_file(
                uid, str((args or {}).get("name") or (args or {}).get("query") or ""),
                str((args or {}).get("file_id") or "")), ensure_ascii=False)
        from . import a2a as A2A
        if tool == "a2a_list":
            return json.dumps(A2A.list_tasks(uid, str((args or {}).get("box") or "inbox"),
                                             str((args or {}).get("status") or "")), ensure_ascii=False)
        if tool == "a2a_send":
            return json.dumps(A2A.send(uid, str((args or {}).get("to_uid") or ""),
                                       str((args or {}).get("intent") or "delegate.task"),
                                       str((args or {}).get("title") or ""),
                                       (args or {}).get("payload")), ensure_ascii=False)
        if tool == "a2a_reply":
            return json.dumps(A2A.reply(uid, (args or {}).get("task_id"),
                                        str((args or {}).get("action") or "done"),
                                        (args or {}).get("result")), ensure_ascii=False)
    except Exception as e:  # noqa: BLE001
        return json.dumps({"error": f"{type(e).__name__}: {str(e)[:200]}"}, ensure_ascii=False)
    return json.dumps({"error": f"unknown action tool: {tool}"}, ensure_ascii=False)


_HIST_LOCK = threading.Lock()
_HISTORY: dict[str, list[dict]] | None = None
_TOOLS_CACHE: dict[str, tuple[float, list[dict]]] = {}   # uid → (ts, tools)：按账号过滤后的工具表
_LOG_RID: contextvars.ContextVar[str] = contextvars.ContextVar("plan_log_rid", default="")


def _log(msg: str) -> None:
    try:
        rid = _LOG_RID.get()
        prefix = f"[{rid}] " if rid else ""
        _LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
        with _LOG_FILE.open("a", encoding="utf-8") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + prefix + str(msg)[:600].replace("\n", " ") + "\n")
    except Exception:  # noqa: BLE001
        pass


# ---- 执行过程（思考过程）步骤事件：SSE activity，供工作台「查看思考过程」展示 ----
_TOOL_ACTIVITY_LABELS = {
    "v5_search": "检索文档与原文",
    "v5_sql": "查询业务数据",
    "table_query": "查询数据表",
    "describe": "查看数据目录",
    "metric_query": "查询业务指标",
    "entity_facts": "查询实体事实",
    "link_query": "查询实体关系",
    "kuzu_query": "查询知识图谱",
    "v5_entity_lookup": "解析实体",
    "resolve_entity": "解析实体",
    "real_graph": "查询真实图谱",
    "approval_query": "查询审批数据",
    "policy_query": "检索真实制度",
    "approval_create_draft": "起草申请单",
    "approval_update_draft": "更新申请草稿",
    "approval_submit": "提交申请",
    "approval_list": "查询本人申请",
}

_ACT_LOCK = threading.Lock()
_ACT_RUNS: dict[str, dict] = {}


def _act_clip(value, limit: int = 140) -> str:
    text = str(value if value is not None else "").replace("\n", " ").strip()
    return text if len(text) <= limit else text[:limit] + "…"


def _act_begin(rid: str, cb) -> None:
    if not callable(cb):
        return
    with _ACT_LOCK:
        _ACT_RUNS[rid] = {"cb": cb, "seq": 0, "ids": {}, "start": {}}


def _act_finish(rid: str) -> None:
    with _ACT_LOCK:
        _ACT_RUNS.pop(rid, None)


def _emit_step(rid: str, step_id: str, kind: str, status: str, label: str, *,
               tool: str | None = None, detail: str | None = None,
               elapsed_ms: float | None = None, rows: int | None = None) -> None:
    with _ACT_LOCK:
        run = _ACT_RUNS.get(rid)
        if not run:
            return
        if step_id not in run["ids"]:
            run["seq"] += 1
            run["ids"][step_id] = run["seq"]
        payload = {"stepId": step_id, "seq": run["ids"][step_id], "kind": kind,
                   "status": status, "label": label}
        if tool:
            payload["tool"] = tool
        if detail:
            payload["detail"] = _act_clip(detail, 240)
        if elapsed_ms is not None:
            payload["elapsedMs"] = int(max(0, elapsed_ms))
        if rows is not None:
            payload["rows"] = int(rows)
        cb = run["cb"]
    try:
        cb(payload)
    except Exception:  # noqa: BLE001
        pass


def _act_start(rid: str, step_id: str, kind: str, label: str, **kw) -> None:
    with _ACT_LOCK:
        run = _ACT_RUNS.get(rid)
        if run:
            run["start"][step_id] = time.monotonic()
    _emit_step(rid, step_id, kind, "running", label, **kw)


def _act_end(rid: str, step_id: str, kind: str, label: str, *, status: str = "done", **kw) -> None:
    with _ACT_LOCK:
        run = _ACT_RUNS.get(rid)
        if not run:
            return
        started = run["start"].pop(step_id, None)
        if started is None:
            return
    kw["elapsed_ms"] = (time.monotonic() - started) * 1000
    _emit_step(rid, step_id, kind, status, label, **kw)


def _act_args(tool: str, args) -> str:
    if isinstance(args, str):
        try:
            args = json.loads(args)
        except Exception:  # noqa: BLE001
            return _act_clip(args, 140)
    if not isinstance(args, dict):
        return _act_clip(args, 140)
    parts: list[str] = []
    for key in ("q", "query", "sql", "cypher", "name", "focus", "title", "kind", "id",
                "table", "metric", "destination", "report_request_id"):
        v = args.get(key)
        if v in (None, ""):
            continue
        raw = key in ("q", "query", "sql", "cypher")
        s = _act_clip(v, 100 if raw else 50)
        parts.append(s if raw or key in ("name", "focus", "title") else f"{key}={s}")
        if len(parts) >= 3:
            break
    if not parts:
        for key, v in list(args.items())[:3]:
            if v not in (None, ""):
                parts.append(f"{key}={_act_clip(v, 50)}")
    return " · ".join(parts)[:160]


def _act_outcome(name: str, text: str) -> tuple[bool, str, int | None]:
    """把工具输出压成一句步骤摘要（只用于执行过程展示，不改证据）。"""
    obj = None
    try:
        obj = S._parse_json(text)
    except Exception:  # noqa: BLE001
        obj = None
    if isinstance(obj, dict) and obj.get("error"):
        note = obj.get("note") or obj.get("message") or obj.get("error")
        return False, "失败：" + _act_clip(note, 140), None
    if isinstance(obj, list) and obj and isinstance(obj[0], dict) and obj[0].get("error"):
        return False, "失败：" + _act_clip(obj[0].get("error"), 140), None
    count = None
    if isinstance(obj, list):
        count = len(obj)
    elif isinstance(obj, dict):
        for key in ("hits", "results", "items", "rows", "facts", "nodes", "data"):
            val = obj.get(key)
            if isinstance(val, list):
                count = len(val)
                break
    if name in ("approval_create_draft", "approval_update_draft", "approval_submit"):
        if isinstance(obj, dict):
            if name == "approval_submit" and obj.get("ok"):
                return True, f"已提交 {obj.get('id') or ''}".strip(), None
            if obj.get("ok") is False:
                return False, "失败：" + _act_clip(obj.get("error") or "操作未成功", 140), None
            if name == "approval_create_draft" and obj.get("id"):
                return True, f"草稿已生成 {obj['id']}", None
            if name == "approval_update_draft" and obj.get("id"):
                return True, f"草稿已更新 {obj['id']}", None
            if name == "approval_create_draft":
                return True, "草稿已生成", None
            if name == "approval_update_draft":
                return True, "草稿已更新", None
        return True, "完成", None
    if name == "v5_search":
        return True, (f"返回 {count} 条相关片段" if count is not None else "检索完成"), count
    if count is not None:
        return True, f"返回 {count} 条结果", count
    if isinstance(obj, dict) and obj.get("note"):
        return True, _act_clip(obj.get("note"), 120), None
    return True, "完成", None


def _plan_summary(plan: dict) -> str:
    kind = str((plan or {}).get("kind") or "")
    if kind == "reply":
        return "直接作答"
    if kind == "done":
        return "信息已足够，准备回答"
    steps = (plan or {}).get("steps") or []
    labels: list[str] = []
    for s in steps[:6]:
        name = str((s or {}).get("tool") or "")
        labels.append(_TOOL_ACTIVITY_LABELS.get(name, name or "工具"))
    if len(steps) > 6:
        labels.append("…")
    return " → ".join(labels)[:160] if labels else "无需调用工具"


def _add_usage(acc: dict | None, resp: dict) -> None:
    """把一次 _llm_ex 的 usage 累加进本次请求的用量桶（成功失败都算一次调用）。"""
    if acc is None:
        return
    acc["calls"] = int(acc.get("calls") or 0) + 1
    u = (resp or {}).get("usage")
    if not isinstance(u, dict):
        return
    try:
        p = int(u.get("prompt_tokens", u.get("input_tokens")) or 0)
    except Exception:  # noqa: BLE001
        p = 0
    try:
        c = int(u.get("completion_tokens", u.get("output_tokens")) or 0)
    except Exception:  # noqa: BLE001
        c = 0
    try:
        t = int(u.get("total_tokens") or (p + c))
    except Exception:  # noqa: BLE001
        t = p + c
    acc["prompt_tokens"] = int(acc.get("prompt_tokens") or 0) + p
    acc["completion_tokens"] = int(acc.get("completion_tokens") or 0) + c
    acc["total_tokens"] = int(acc.get("total_tokens") or 0) + t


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


_SQL_TABLE_RE = re.compile(r"(?i)\b(?:from|join)\s+\"?([a-z_][a-z0-9_]*)\"?")


def _facts_from_executed(executed: list[dict], limit: int = 10) -> list[dict]:
    """从本轮工具结果里抽关键数（label / value / scope）——给下一轮追问当「上一轮结论」。
    只认 {columns, rows} 形状的结果（v5_sql / table_query / metric_query 都有）；
    口径取该步的 note（没有就看结果里的 title/note）。"""
    facts: list[dict] = []
    for e in executed or []:
        if len(facts) >= limit:
            break
        text = str(e.get("text") or "").strip()
        if not text.startswith("{"):
            continue
        try:
            obj = json.loads(text)
        except Exception:  # noqa: BLE001
            continue
        if not isinstance(obj, dict):
            continue
        rows = obj.get("rows")
        cols = obj.get("columns")
        note = str(e.get("note") or "").strip()
        sc = (note or str(obj.get("title") or obj.get("note") or "").strip())[:120]
        if not isinstance(rows, list) or not rows or not isinstance(cols, list) or not cols:
            continue
        for r in rows:
            if len(facts) >= limit:
                break
            if isinstance(r, dict):
                vals = [r.get(c) for c in cols]
            elif isinstance(r, (list, tuple)):
                vals = list(r)
            else:
                continue
            if not vals:
                continue
            dims = [str(v) for v in vals[:-1] if v is not None and str(v).strip()]
            vcol = str(cols[-1]) if cols else ""
            if dims:
                label = (vcol + "（" + " / ".join(dims) + "）") if vcol else " / ".join(dims)
            else:
                label = vcol or sc
            facts.append({"label": label[:120], "value": str(vals[-1])[:60], "scope": sc})
    return facts


def _tables_from_executed(executed: list[dict]) -> list[str]:
    """本轮用到的表（args.table / SQL 里的 FROM、JOIN）——给下一轮追问当「上轮查过什么」。"""
    out: list[str] = []
    for e in executed or []:
        a = e.get("args") if isinstance(e.get("args"), dict) else {}
        t = a.get("table")
        if t:
            out.append(str(t))
        sql = str(a.get("sql") or "")
        if sql:
            for m in _SQL_TABLE_RE.finditer(sql):
                out.append(m.group(1))
    seen: set[str] = set()
    uniq: list[str] = []
    for x in out:
        k = x.lower()
        if k not in seen:
            seen.add(k)
            uniq.append(x)
    return uniq[:12]


def _remember(uid: str, sid: str, q: str, a: str, executed: list[dict] | None = None) -> None:
    with _HIST_LOCK:
        h = _load_hist()
        key = _hist_key(uid, sid)
        arr = list(h.get(key) or [])
        now = time.time()
        item: dict = {"q": q, "a": str(a)[:1200], "ts": int(now)}
        try:
            facts = _facts_from_executed(executed or [])
            if facts:
                item["facts"] = facts
            tables = _tables_from_executed(executed or [])
            if tables:
                item["tables"] = tables
        except Exception:  # noqa: BLE001
            pass
        arr.append(item)
        h[key] = arr[-6:]
        # 清理：30 天没动的会话历史删掉；key 太多时只留最近 500 个
        try:
            cut = now - 30 * 86400
            kept = {k: v for k, v in h.items()
                    if v and (v[-1].get("ts") is None or float(v[-1].get("ts") or 0) >= cut)}
            if len(kept) > 500:
                old = sorted(kept, key=lambda k: float((kept[k][-1] or {}).get("ts") or 0))[: len(kept) - 500]
                for k in old:
                    kept.pop(k, None)
            h.clear(); h.update(kept)     # 原地改：_HISTORY 缓存与落盘保持一致
        except Exception:  # noqa: BLE001
            pass
        try:
            HIST_FILE.parent.mkdir(parents=True, exist_ok=True)
            tmp = HIST_FILE.with_name(HIST_FILE.name + f".{os.getpid()}.{threading.get_ident()}.tmp")
            tmp.write_text(json.dumps(h, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, HIST_FILE)      # 原子替换：写到一半被杀不会把历史写成半截 JSON
        except Exception:  # noqa: BLE001
            pass


def _history_text(uid: str, sid: str) -> str:
    """最近 3 轮：问题 + 结论 + 关键数（按口径分组）+ 用到的表。老条目没有 facts 就只印问答。"""
    blocks = []
    for x in _history(uid, sid)[-3:]:
        lines = [f"用户：{x.get('q','')}", f"助手：{str(x.get('a',''))[:1200]}"]
        facts = x.get("facts") or []
        if facts:
            groups: dict[str, list[str]] = {}
            for f in facts:
                try:
                    sc = str(f.get("scope") or "")
                    s = f"{f.get('label','')} = {f.get('value','')}"
                except Exception:  # noqa: BLE001
                    continue
                groups.setdefault(sc, []).append(s)
            for sc, items in groups.items():
                lines.append(("上一轮关键数（" + sc + "）：" if sc else "上一轮关键数：") + "；".join(items))
        tables = x.get("tables") or []
        if tables:
            lines.append("上轮用到的表：" + "、".join(str(t) for t in tables[:12]))
        blocks.append("\n".join(lines))
    return "\n".join(blocks)


def _user_identity(uid: str) -> str:
    """当前登录用户（姓名/uid/部门）——给计划用的 prompt 带上，免得「我的下属」我不知道我是谁。
    2026-12-24 从砚台库（users/departments）改读本地 v5 库的 app_user/app_department。"""
    try:
        from . import auth
        u = auth.get_user(str(uid))
        if u:
            s = (f"{u['username']}（uid {uid}，部门 {u.get('department_name') or '未设置'}，"
                 f"平台角色 {u.get('role') or 'user'}）")
            try:
                from . import real_org as RO
                e = RO.by_uid(str(uid))
                if e:
                    s = s[:-1] + (f"，真实组织员工 employee_id {e['employee_id']}，{e['department']} "
                                  f"{e['position']}，{e['level']}，上级 {e['manager_id'] or '无'}"
                                  + (f"，治理角色 {'/'.join(e['roles'])}" if e.get("roles") else "") + "）")
            except Exception:  # noqa: BLE001
                pass
            return s
    except Exception:  # noqa: BLE001
        pass
    return f"uid {uid}"


def _agent_persona(uid: str) -> str:
    """这个账号的 agent 身份/职责（agent_profile.persona）——塞进规划和作答的 system prompt。"""
    try:
        from . import agent as AG
        p = AG.get_profile(str(uid))
        name = str(p.get("name") or "").strip()
        txt = str(p.get("persona") or "").strip()
        if not (name or txt):
            return ""
        if txt:
            return f"你的 agent 身份与职责：{txt}"
        return f"你的 agent：{name or uid}"
    except Exception:  # noqa: BLE001
        return ""


_REAL_SCHEMA_TEXT = (
    "real_employee(employee_id, uid, display_name, real_name, department, departments, "
    "position, level, manager_id, roles, status)；"
    "real_department(name, head_emp, note)；"
    "real_documents(doc_id, title, category, source_file, chars, chunk_count, permission)"
    "（真实企业独立库 v5_real：没有模拟公司的 employee/contract/order/revenue/gpu 等业务表）"
)

_REAL_ALLOWED_TOOLS = {
    "v5_search", "v5_sql", "table_query", "describe", "approval_query", "policy_query", "real_graph",
}
_REAL_ONLY_TOOLS = {"approval_query", "policy_query", "real_graph"}


def _is_real_uid(uid: str) -> bool:
    """当前账号是否真实企业域（独立库 v5_real）。"""
    try:
        from . import auth
        u = auth.get_user(str(uid))
        return bool(u and u.get("domain") == "real")
    except Exception:  # noqa: BLE001
        return False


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
    """按 uid 取这个 agent 的工具表：MCP 的全部工具 − 权限不够的 + profile 附加的。
    12-24：按权限提前过滤（kuzu_query 只有 boss），免得模型去试没权限的表；缓存按 uid 分开。"""
    now = time.time()
    hit = _TOOLS_CACHE.get(uid)
    if hit and now - hit[0] < 120:
        return hit[1]
    import asyncio
    last_err = ""
    for attempt in range(1, 4):  # 取工具列表失败（MCP 刚重启/短暂超时）重试最多 3 次
        try:
            tools = asyncio.run(_list_tools_async(uid))
            if tools:
                try:
                    from . import agent as AG
                    pol = AG.tool_policy(uid)
                    deny, extra = set(pol.get("deny") or []), set(pol.get("extra") or [])
                    tools = [t for t in tools if t["name"] not in deny or t["name"] in extra]
                except Exception as e:  # noqa: BLE001
                    _log(f"tool_policy fail（不过滤）: {type(e).__name__}: {str(e)[:120]}")
                if _is_real_uid(uid):
                    # 真实企业域：只保留真实域安全工具（独立库 v5_real），不暴露模拟指标/图谱
                    tools = [t for t in tools if t["name"] in _REAL_ALLOWED_TOOLS]
                else:
                    tools = [t for t in tools if t["name"] not in _REAL_ONLY_TOOLS]
                tools = list(tools) + list(_ACTION_TOOLS)     # 本地动作工具（审批草稿/提交/列表）
                _TOOLS_CACHE[uid] = (now, tools)
                return tools
            last_err = "empty_tools"
        except Exception as e:  # noqa: BLE001
            last_err = f"{type(e).__name__}: {str(e)[:160]}"
        if attempt < 3:
            _log(f"list_tools retry {attempt}: {last_err}")
            time.sleep(0.5 * attempt)
    _log(f"list_tools fail (3 次): {last_err}")
    return []


def _plan_messages(uid: str, question: str, sid: str,
                   only: set[str] | None = None, exclude: set[str] | None = None,
                   task_hint: bool = False) -> list[dict]:
    import datetime
    tools = _tools(uid)
    if only is not None:
        tools = [t for t in tools if t["name"] in only]
    if exclude:
        tools = [t for t in tools if t["name"] not in exclude]
    tool_txt = json.dumps(tools, ensure_ascii=False, separators=(",", ":"))
    real = _is_real_uid(uid)
    schema = _REAL_SCHEMA_TEXT if real else S._schema_text()
    hist = _history_text(uid, sid)
    sys = (
        "你是 V5 数据助手的规划器（和答题的是同一个模型，不是另一个小模型）。"
        "你负责分段把用户问题拆成交给宿主执行的工具计划，不负责写最终回答。\n"
        "只输出一个 JSON 对象，不要 markdown、不要解释：\n"
        '  有工具调用：{"steps":[{"tool":"工具名","args":{...},"note":"这一步的口径"}, ...], "more": false, "hint": ""}\n'
        '  不需要工具（闲聊/拒答/澄清）：{"steps":[],"reply":"给用户的一句话"}\n'
        "每步可带 note（可选，≤120 字）：写清这一步的口径/范围（全公司还是某部门、按什么过滤、哪段时间）；"
        "宿主会把它带进最终作答的步骤抬头，回答里的归属和范围必须与 note 一致。"
        "分段规则：每段最多 4 步，段内每个步骤的 args 必须完整、可独立执行（不能引用同段前面步骤的结果）。"
        "复杂问题可以分段：第一段先做最少量的探查（describe 看字段、metric_query/describe 看指标和取值、grep 看文档），"
        "把 more 设为 true，并在 hint 用一句话写明下一段要确认什么；宿主执行完会把结果送回来，你再据此规划下一段。"
        "最多 3 段；能一段查完的就不要分段（more=false 或省略）。不要为了省事把不确定的列名/口径硬写进一条大 SQL。\n"
        "规则：\n"
        "1) 每段最多 4 步；互不依赖的步骤放同段。确实要引用前一步结果的，放到下一段（more=true），"
        "不要硬塞进一条 SQL；同一段内能一条 SQL/一个工具解决的不要拆。\n"
        "2) 只查必需的：不要为同一目标重复调用；能由已有结果加总/对照得出的数不要另查。"
        "问「最近/近期」至少含一条分月（或最近 3–6 个月）的趋势查询，别只给全年汇总；"
        "指标维度没把握（按部门/负责人等）优先用 v5_sql 直接算，别对多个指标连试同一个不支持的维度；"
        "语义指标直接 metric_query（如 GPU 利用率 → metric='gpu_utilization'、API 用量 → 'api_usage'、在职人数 → 'headcount'），"
        "不要用 v5_sql 去查权限包外的汇总表（如 gpu_revenue_month，RD 无权限）。\n"
        "3) 表名、字段名必须来自下方 schema；不要猜列名。制度/规则/条款/编号/原话优先 v5_search(mode='grep')；"
        "问「有哪些制度/制度清单」用 v5_search(mode='grep', query='文档编号')；概念问法用默认 hybrid。\n"
        + (
            "3b) 数据域：当前账号 = 真实企业数据域（独立库 v5_real）。真实企业的制度规范、组织架构/人员名单"
            "只能通过 v5_search(dataset='real') 查，统计只能通过 v5_sql / table_query 查 real_employee、"
            "real_department、real_documents；不要查模拟域的表/指标/图谱。\n"
            if real else
            "3b) 数据域：默认 dataset='synthetic'（拟造的 V5 演示公司）。真实企业的制度规范、"
            "组织架构/人员名单存在 dataset='real'（docx 文档，没有 SQL 表/指标）——问真实企业/真实数据时，"
            "v5_search（以及 describe 文档清单）传 dataset='real'；别把两家的资料混着答，也不要默认去查 real。\n"
        )
        + "4) 权限由宿主按当前账号过滤；拿不到就如实回复没权限，不要换表硬凑。\n"
        "5) 只有含糊到无法判断要哪张表/哪个指标才 reply 澄清；时间/口径稍模糊（如「最近」「业绩」）不要反问——"
        "选合理默认（最近看近半年或本年度，业绩看合同额/回款/订单等，必要时分段多步），并在回答里说明口径。"
        "预测/主观评价/超出 V5 数据：steps=[] 并在 reply 说明做不到。\n"
        "6) 同一账号的可用工具、参数 schema（JSON）：\n" + tool_txt + "\n"
        "7) 当前日期：" + datetime.date.today().isoformat() + "；当前登录用户：" + _user_identity(uid) + "\n"
        + (("7b) " + _agent_persona(uid) + "\n") if _agent_persona(uid) else "")
        + "8) 数据库表结构（表名: 列名）：\n" + schema + "\n"
        + (
            "8b) real_employee.department 的取值：用 v5_sql 查 SELECT DISTINCT department FROM real_employee，"
            "或 v5_search(dataset='real') 查组织架构文档；不要套用模拟公司部门列表。\n"
            if real else
            "8b) employee.department / department.name 的取值：交付一部、交付二部、产品部、人事行政部、售前方案部、"
            "客户成功部、市场部、平台研发部、总经办、算法研究部、财务部、销售部\n"
        )
        + "9) 可用语义指标 key：" + S.SEMANTIC_METRICS + "\n"
        "10) 按制度办事（task）：用户说「我要报销…」「帮我按制度申请…」这类要办成一件具体的事（不是只问规定）时：\n"
        "  a) 先查制度原文：v5_search(dataset='real')；真实制度文件名有《费用报销管理办法》《差旅费用管理办法》《资金支付管理办法》"
        "《财务票据及印章管理办法》《银行账户管理办法》《会计核算办法》等（还有人事协议模板、组织架构、人员名单）。"
        "query 用制度名或条款词（如「差旅费用管理办法」「住宿标准」「审批」）；一次没搜到要换个 query 再试，别搜一次就断定没有；"
        "mode 用默认 hybrid（别传 grep 拿一长串词去搜——grep 要求每个词都命中，长 query 会是 0 条；grep 只用于单个词/编号/原话，grep 0 命中就改 hybrid 重查）；\n"
        "  b) 再查要用的数据：真实组织在 real_employee（列：employee_id, uid, display_name, department, departments, position, level, manager_id, roles, status）"
        "和 real_department（name, head_emp）；用 v5_sql 查这两张表（真实域账号只能查它们）。"
        "找申请人自己（用登录用户 uid 对 real_employee.uid）的 level/department/position/manager_id/roles；不要用模拟 employee/department 表；\n"
        "  c) 不要先用 reply 反问缺失信息；只要用户表达了办事意图（申请/报销/请款/付款/用印/会议/培训/入职/离职等），"
        "就直接调 approval_create_draft 生成草稿：已知信息填进 fields，未知字段写「待补」；"
        "在回复里列出待补项，并告诉用户可直接在草稿卡片上填写/选择后保存并提交（不要一问一答）。"
        "只有用户只是问制度规定/流程（不是办事）才不建草稿；\n"
        "  d) 算清楚后调 approval_create_draft 生成草稿（不要调 approval_submit）——草稿就是你能做的事，"
        "不要说「V5 没有提交入口/要你自己去财务交单」；模板栏目没全拿到就照拿到的填、缺的写进 fields 的待补项：\n"
        "     args={kind:'expense'等, title, fields:{申请单字段}, basis:[{chunkId, quote}], amount, steps:[{approver_emp, role_label, basis:{chunkId, quote}}]}\n"
        "     - fields 优先照制度里的固定模板/附表来：先看制度/附件里有没有对应表单（如《会议申请表》《差旅费用报销单》等，附件可能单独成块，可用 grep 搜「申请表」「报销单」），"
        "有就照模板的栏目名和顺序填（basis 里标上模板 chunkId）；没有模板（或找到的是别场景的表，如《会议申请表》是事前申请不是报销单）就按制度要求自己拟 fields，别漏制度点名要填的内容，别因为模板不匹配就不建草稿；\n"
        "     - basis 必须来自你实际读到的制度 chunk（chunkId 原文里给的那个，quote 摘一句原话）；\n"
        "     - steps 是审批链：照制度/模板上的审批栏，到 real_employee 表里找真实员工（approver_emp 填 employee_id 如 RE-09，别填 uid；role_label 写角色；"
        "查 v5_sql: select employee_id, uid, display_name, position, department, manager_id, roles from real_employee）。"
        "本套真实组织：总经理/执行董事 蒋总 ceo_jiang；财务部兼人事部部长（法人）胡部长 fin_hu；技术部部长（监事）杜部长 tech_du；"
        "运营部部长 吴部长 ops_wu；首席科学家 胡首席 sci_hu；技术顾问 田顾问 adv_tian；技术部工程师 余工程师 dev_yu；"
        "运营部产品经理 夏经理 pm_xia（其余照 real_employee 查）。"
        "审批链按制度+组织：部门负责人=该员工的上级（manager 链里的部长）或 real_department.head_emp；财务负责人=财务部部长（胡部长）；总经理=蒋总。"
        "同一人兼两个角色时按制度要逐级签两次、不要合并：steps 里同一个人可出现两次（role_label 不同，如「业务审批·总经理」「资金审批·总经理」）；"
        "申请人自己不能列为审批人：按制度该找的人是申请人本人时跳过这步、往上一级（必要时到总经理）；"
        "每个审批栏（如 部门负责人意见 / 人事部门意见 / 公司领导审批）都要找到人，别偷懒写「待补」——approver_emp 是「待补」的那一步会让整张草稿提交被拒；\n"
        "     - steps 要完整覆盖制度里的审批层级（含按金额阈值加的上级：如 ≥1000 元要加总经理）；正文里提到的审批层级必须和 steps 一致，"
        "不能正文说还要总经理、steps 却漏了；也不要说「没找到某人」却把他填进 steps；\n"
        "  e) 草稿生成后，在回复里告诉用户：草稿号 AP-…、已填要点、待补项、审批链，"
        "并提示用户可直接在草稿卡片上填写/选择后保存并提交（不需要逐项问答）；\n"
        "  f) 只有用户明确说「确认提交 / 提交 AP-…」时，才调 approval_submit(id)；\n"
        "  f2) 用户补充/修改草稿信息（如日期、事由、金额、地点等）时：先用 approval_list(box='mine', status='draft') "
        "找最近一条本人草稿（或用户给的 AP-…），再调 approval_update_draft(id, fields) 更新草稿（只传要改的字段），"
        "不要反问；回复更新后的草稿与剩余待补项。\n"
        "  g) 只是问规定/标准/流程怎么走（如「住宿标准是多少」「报销要什么材料」）照原样回答，不要建草稿。\n"
        "  i) 服务端硬规则（submit 时会校验，不过就 400）：报销/付款 ≥1000 元 → 业务审批（部门负责人→总经理）+ 资金审批（财务负责人→总经理）逐级两次签（总经理同一人出现两次，role_label 不同）；"
        "金额 <1000 元 → 至少 部门负责人 + 财务负责人；差旅请款单次 ≤3000 元；资金调拨 ≥10 万元加总经理；"
        "业务招待费 / 公章合同章 / 请假考勤 / 采购立项 / 合同评审 = 制度缺口（POLICY_GAP）→ 别建草稿，回复说制度里没有、转人工。\n"
        "  j) 检索：v5_search 传 k=8，mode 用默认 hybrid（grep 只给单词/编号，长串用 grep 会 0 命中）；query 用制度原名（「差旅费用管理办法」「费用报销管理办法」）；只取回首段总则时，再换「住宿标准」「交通费」「出差审批」「报销单」等词补查（一次拿不全全部条款）。\n"
        "  k) 出差申请（用户说「我要去外地出差 N 天」「出差申请」「帮我办出差申请」）：kind='travel_application'，title「出差申请·<目的地> N 天」，"
        "fields 含 出差人/目的地/起止日期/天数/事由，amount 不填；steps 按差旅办法 5.1.2：部门负责人（直属上级/部长）→ 总经理（蒋总）；提交走审批。\n"
        "  l) 差旅报销/差旅请款（kind=expense 且涉及差旅/出差，或 kind=travel_advance）：create_draft 要带 link_request_id 指向本人已 approved 的 travel_application"
        "（先 approval_list 找本人已批准的出差申请；没有就告诉用户先办出差申请，别硬开）；没传 link_request_id 时服务端会拒（未批出差申请不得报销）。\n"
        "  m) 差旅报销 fields **必须**用固定键、数值型（英文键名别改成中文，服务端要按制度重算金额，缺了会被拒）："
        '例如 fields={"destination":"北京","days":3,"nights":2,"hotel":1500,"train":1200,"meals":150,"local":90,"reason":"客户现场交付"}；'
        "键说明：destination（城市）、days（自然天数）、nights（住宿晚数）、hotel（住宿费合计，元）、train（城市间交通费，元）、"
        "meals（伙食补助，元）、local（市内交通费，元）、reason；金额一律写数字（150 不是「150 元」）；"
        "amount 必须 = 按制度重算的应报金额：min(hotel, 职级上限×nights) + train + meals + local"
        "（职级看 real_employee.level：经理及以上/员工；住宿上限：北上广深 600/450，省会等 400/300，其他 300/220）；"
        "超过住宿上限的部分自理、不进 amount。出差申请 fields 固定键：destination、days、start、end、reason。\n"
        "  h) 办事题别把 3 段都花在检索上：v5_search(dataset='real') 一般 1~2 次就够（换同义词反复搜同一件事没用）；"
        "查到制度和员工信息后，最迟第 3 段的上半段就把 approval_create_draft 放进 steps 出草稿；"
        "办事题的 JSON 顶层带上 task: true（例如 {\"task\":true,\"steps\":[...],\"more\":false}），问答不用带。"
    )
    if real:
        sys += (
            "\n【真实企业数据域（当前登录账号 = 真实域，独立库 v5_real，与模拟数据严格隔离）】\n"
            "  - 可用工具：v5_search / v5_sql / table_query / describe / approval_query / policy_query / real_graph + 审批动作工具"
            "（approval_create_draft / approval_submit / approval_list）；模拟域指标、模拟图谱、模拟业务表不可用（已隐藏）。\n"
            "  - 制度/流程/组织/人员名单：v5_search(query=..., dataset='real', k=8, mode='hybrid')；重查可换关键词。"
            "制度分类统计/制度清单直接出图表用 policy_query(mode='stats', category=可选)；"
            "把匹配制度条款做成表格用 policy_query(mode='search', q=关键词)。\n"
            "  - 组织统计（在职人数、各部门人数、岗位/汇报关系、审批链找人）：v5_sql 只查 real_employee / real_department / real_documents；"
            "例如 SELECT department, count(*) AS headcount FROM real_employee WHERE status='在职' GROUP BY department ORDER BY headcount DESC。\n"
            "  - 审批查询/统计：用 approval_query（不要用 v5_sql 查审批表，审批表不在 SQL 白名单）："
            "统计用 approval_query(mode='stats', group_by='status'|'kind'|'dept')（默认 group_by='status'；"
            "「按类型/按部门统计审批」传 kind/dept）；列表/待办用 approval_query(mode='list', box='mine'|'todo'|'done'|'all')。\n"
            "  - 真实图谱：问真实组织关系或制度依据时用 real_graph（独立 real.kuzu + real_ontology.json）："
            "如「我们公司的整体人员架构」→ real_graph(focus='组织架构')；「我们部门成员」→ real_graph(focus='我们部门')；"
            "「AI应用开发工程师都有谁」→ real_graph(focus='AI应用开发工程师')；"
            "「余工程师的上级是谁」→ real_graph(focus='余工程师', depth='auto')；"
            "「技术部负责人是谁」→ real_graph(focus='技术部')；「差旅费用报销依据哪些制度/条款」→ real_graph(focus='差旅费用报销')；"
            "也可 real_graph(mode='search', q='胡') 搜索实体。focus 直接传实体名/id，不用先猜 id。\n"
            "  - 真实域没有财务/营收/合同/订单/回款/API/GPU 等业务数据：被问到就如实说真实数据里没有，不要编造，也不要拿模拟数据顶替。\n"
            "  - 表中阈值、住宿标准、审批链等业务规则以 v5_search(dataset='real') 查到的制度原文为准。\n"
        )
    if only is not None:
        sys += ("\n【本轮特别指示】只允许调用这些工具：" + "、".join(sorted(only)) +
                "；不要再调用检索/查询工具。依据前面已拿到的结果直接出草稿，缺的栏目写「待补」。")
    if task_hint and only is None:
        sys += ("\n【已识别为办事 task】按第 10 条办：先查制度(real)+查员工，算清后调 approval_create_draft 出草稿；"
                "JSON 顶层带 task:true；别一直查，也别当问答答完就完。")
    sys += (
        "\n11) 用户文件：用户上传的文件存在他自己的用户文件库（只有本人能搜到，v5_search 会自动一起搜）。"
        "用户问「我有哪些文件/上传过什么」→ file_list；用户说「把之前那份删了 / 删掉 XX」→ 先 file_list 看看，"
        "再 file_delete（传 file_id 或 name）；匹配到多份或不确定是哪份时把候选告诉用户，别乱删。\n"
    )
    sys += (
        "\n12) agent 之间只走任务表（不直聊、留痕）：要请别的账号的 agent 办事/问信息，用 a2a_send"
        "（to_uid 是真实账号 uid：ceo_jiang / sci_hu / adv_tian / fin_hu / ops_wu / pm_xia / tech_du / dev_yu；"
        "intent 只用 delegate.task 或 info.request；title 写清要什么，payload 放细节）；"
        "看发给我的任务用 a2a_list(box='inbox')，处理完用 a2a_reply(task_id, action='done'|'reject', result)。"
        "发出去后对方不会立刻回，要告诉用户已发给谁、等对方处理。\n"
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
        stp = {"tool": name, "args": args}
        note = str(st.get("note") or "").strip()[:120]
        if note:
            stp["note"] = note
        steps.append(stp)
    if steps:
        out = {"kind": "steps", "steps": steps, "more": bool(obj.get("more")),
               "hint": str(obj.get("hint") or "").strip()[:300]}
        if obj.get("task") is True:
            out["task"] = True      # 办事（task）题：宿主据此走「阶段→工具白名单」
        return out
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
          allow_done: bool = False, hard_deadline: float | None = None,
          usage: dict | None = None, only: set[str] | None = None,
          exclude: set[str] | None = None, task_hint: bool = False):
    """出计划：规划调用失败（空响应/超时/被截断/不是合法 JSON）后原地重试，
    最多重试 _PLAN_RETRIES 次，且受 _PLAN_DEADLINE 总时限约束；全失败才返回 None 回落砚台。
    base_msgs：续段的起点消息（含上一段结果）；不传就用首段 _plan_messages。
    allow_done：续段允许 {"steps":[],"done":true} 表示查够了。
    only：本轮只准用这些工具（task 阶段白名单，force_draft 时 = {approval_create_draft}）；
    exclude：本轮禁用的工具（配额用完的）。
    返回 (plan, msgs, raw)；失败返回 None。"""
    tools = _tools(uid)
    if only is not None:
        tools = [t for t in tools if t["name"] in only]
    if exclude:
        tools = [t for t in tools if t["name"] not in exclude]
    valid = {t["name"] for t in tools}
    if not valid:
        _log("plan fail: 拿不到工具列表（MCP 8771 未起或鉴权失败）")
        return None
    msgs = list(base_msgs) if base_msgs is not None else _plan_messages(uid, question, sid,
                                                                       only=only, exclude=exclude,
                                                                       task_hint=task_hint)
    if base_msgs is not None and only is not None:
        msgs = list(base_msgs) + [{"role": "user", "content":
                                   "本轮只允许调用这些工具：" + "、".join(sorted(only)) +
                                   "；不要再查新的东西，依据上面已拿到的结果直接出草稿（缺的栏目写「待补」）。"}]
    max_tokens = _PLAN_MAX_TOKENS
    deadline = time.monotonic() + _PLAN_DEADLINE
    if hard_deadline is not None:
        deadline = min(deadline, hard_deadline)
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
        _add_usage(usage, resp)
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
    "- 每个数字都必须能在下面的步骤结果里找到（或由它们直接相加/相除得到）；找不到的数不要写，宁可不写或说没有；\n"
    "- 步骤抬头里的「口径」写的是全公司就不能说成某个部门、写的是某人名下就不能说成全公司；范围/归因必须与口径一致；\n"
    "- 结果为空/报错/没有就如实说 V5 数据里没有或查不到，并说明缺哪一块；多条结果要综合，不重复说同一个数；\n"
    "- 结果里出现权限被拒的（没有权限）：就明说这块当前账号没权限（不要说成没数据），其余有结果的照常答；\n"
    "- 问的是预测/推荐/主观评价而结果里没有：直接说 V5 数据里没有这项。"
)

_NUM_TOKEN_RE = re.compile(r"(?<![0-9A-Za-z_.])(\d[\d,]*(?:\.\d+)?)\s*(万|亿)?%?")
_SMALL_INT = 12


def _num_values(text: str) -> list[tuple[Decimal, str]]:
    """抽数字（带 万/亿 换算）；返回 (数值, 原样 token)。"""
    out: list[tuple[Decimal, str]] = []
    for m in _NUM_TOKEN_RE.finditer(text or ""):
        raw = m.group(1).replace(",", "")
        unit = m.group(2) or ""
        try:
            v = Decimal(raw)
        except Exception:  # noqa: BLE001
            continue
        if unit == "万":
            v *= Decimal(10000)
        elif unit == "亿":
            v *= Decimal(100000000)
        out.append((v, m.group(0).strip()))
    return out


def _close(a: Decimal, b: Decimal) -> bool:
    """答案数能对回结果数：相等，或在 0.5% 相对误差内（四舍五入/约数）。"""
    if a == b:
        return True
    if b != 0 and abs(a - b) <= abs(b) * Decimal("0.005"):
        return True
    # 小数点后保留位造成的差异（如 6427.0 万 vs 64270000）
    return abs(a - b) <= Decimal("0.01")


def _ground_numbers(answer: str, executed: list[dict]) -> list[str]:
    """compose 之后的可追溯核数（确定性，不调模型）：答案里的数字能不能在工具结果里找到。
    只核「有单位/大数」：跳过 ≤12 的小整数、年份（2000–2100）；找不到的收集原样 token。"""
    pool: list[Decimal] = []
    for e in executed:
        for v, _ in _num_values(str(e.get("text") or "")):
            pool.append(v)
    unverified: list[str] = []
    seen = set()
    for v, tok in _num_values(answer or ""):
        if tok.endswith("%") or tok.endswith("％"):
            continue  # 百分比多是除法派生，不去硬核（误报比漏报更吵）
        raw = tok.replace(",", "").rstrip("万亿%").strip()
        try:
            bare = Decimal(raw)
        except Exception:  # noqa: BLE001
            continue
        if not any(ch in tok for ch in "万亿%") and bare == bare.to_integral_value() and (
                abs(bare) <= _SMALL_INT or 2000 <= bare <= 2100):
            continue
        if any(_close(v, r) for r in pool):
            continue
        if tok not in seen:
            seen.add(tok)
            unverified.append(tok)
    return unverified


def _compose(uid: str, question: str, sid: str, executed: list[dict], fix_note: str = "",
             timeout: float = 90.0, usage: dict | None = None) -> str:
    hist = _history_text(uid, sid)
    lines = []
    for i, e in enumerate(executed, 1):
        note = str(e.get("note") or "").strip()
        head = f"--- 步骤 {i}：{e['tool']} 参数 {json.dumps(e['args'], ensure_ascii=False)[:400]}"
        if note:
            head += f"（口径：{note}）"
        lines.append(head)
        lines.append((e["text"] or "")[:5000])
    user = (("最近对话：\n" + hist + "\n\n") if hist else "")
    user += f"用户问题：{question}\n\n宿主执行的步骤与结果：\n" + "\n".join(lines)
    if fix_note:
        user += "\n\n注意：" + fix_note
    _sys = _ANSWER_SYS + (("\n\n" + _agent_persona(uid)) if _agent_persona(uid) else "")
    msgs = [{"role": "system", "content": _sys}, {"role": "user", "content": user}]
    # 作答也吃 reasoning token：复杂结果下 1200 会光想不说（content 空、finish=length）。
    # 初始 3000；失败（空内容/被截断）放宽到 4000 再试一次，不直接回落砚台。
    max_tokens = _COMPOSE_MAX_TOKENS
    c_t0 = time.monotonic()
    for attempt in range(1, 3):
        remaining = timeout - (time.monotonic() - c_t0)
        if remaining < 5:
            _log(f"compose stop: 总时限只剩 {remaining:.1f}s，不再重试")
            break
        resp = S._llm_ex(msgs, max_tokens=max_tokens, temperature=0.1 if attempt == 1 else 0.2,
                         timeout=min(90.0, remaining))
        _add_usage(usage, resp)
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


def _step_key(st: dict) -> str:
    return st["tool"] + "|" + json.dumps(st["args"], ensure_ascii=False, sort_keys=True)


# 每个工具在单次请求里的调用配额（防止它对着同一个工具反复乱翻；写动作只给 1 次）
_TOOL_CAPS = {"v5_search": 8, "v5_sql": 6, "describe": 4, "table_query": 4, "metric_query": 4,
              "entity_facts": 4, "link_query": 4, "kuzu_query": 3,
              "approval_create_draft": 1, "approval_update_draft": 3, "approval_submit": 1, "approval_list": 3}


def _exhausted_tools(executed: list[dict]) -> set[str]:
    """这次请求里配额用完的工具 → 下一轮规划的表里把它们拿掉。"""
    hits: dict[str, int] = {}
    for e in executed or []:
        n = e.get("tool")
        if n:
            hits[n] = hits.get(n, 0) + 1
    return {n for n, cap in _TOOL_CAPS.items() if hits.get(n, 0) >= cap}


# 办事（task）意图的规则判断（12-24：不再全靠语气/模型）——命中就当 task；前端也可显式传 mode=task
_TASK_HINT_RE = re.compile(
    r"(帮我办|替我办|帮我起草|帮我申请|帮我提交|请帮我[^，。？?]{0,8}(申请|报销|起草|办一?下)"
    r"|我要(报销|申请|起草|付款|用章|请假)|帮我走.{0,6}审批|提交(?:一下)?(?:申请|报销))"
)


def _looks_like_task(q: str) -> bool:
    return bool(_TASK_HINT_RE.search(str(q or "")))


class GState(TypedDict, total=False):
    request_id: str
    uid: str
    question: str
    sid: str
    started_ts: float
    usage: dict
    executed: list
    plan: dict | None
    plan_msgs: list | None
    raw_plan: str
    exec_from: int
    step_idx: int
    rounds: int
    phase: str
    base_msgs: list | None
    force_compose: bool
    failed: bool
    final_result: dict | None
    task_mode: bool
    force_draft: bool
    task_hint: bool


def _usage0() -> dict:
    return {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0, "calls": 0}


def _deadline_ts(st: GState) -> float:
    return float(st.get("started_ts") or time.time()) + _RUN_DEADLINE


def _remaining(st: GState) -> float:
    return max(0.0, _deadline_ts(st) - time.time())


def _timeout_result(st: GState, answer: str | None = None) -> dict:
    executed = st.get("executed") or []
    return {
        "answer": answer or f"这次处理超过 {int(_RUN_DEADLINE)} 秒还没查完，先停下了；请稍后再试，或把问题拆小一点。",
        "turn_items": _items_of(executed),
        "mode": "plan-execute-timeout",
        "usage": dict(st.get("usage") or _usage0()),
        "unverified": [],
    }


def node_plan(st: GState) -> dict:
    uid, q, sid = st["uid"], st["question"], st["sid"]
    rid = str(st.get("request_id") or "")
    rounds = int(st.get("rounds") or 0)
    usage = dict(st.get("usage") or _usage0())
    _act_end(rid, "understand", "phase", "理解问题")
    if _remaining(st) <= 0.5:
        st2 = {**st, "usage": usage}
        return {"usage": usage, "final_result": _timeout_result(st2)}
    plan_label = "生成查询计划" if rounds == 0 else "调整查询计划"
    plan_step = f"plan-{rounds}"
    _act_start(rid, plan_step, "phase", plan_label)
    hard_mono = time.monotonic() + max(1.0, _remaining(st))
    only = {"approval_create_draft"} if st.get("force_draft") else None
    excl = None if only is not None else _exhausted_tools(st.get("executed") or [])
    p = _plan(uid, q, sid, base_msgs=st.get("base_msgs"), allow_done=rounds > 0,
                hard_deadline=hard_mono, usage=usage, only=only, exclude=excl,
                task_hint=bool(st.get("task_hint")))
    if not p or not p[0]:
        _act_end(rid, plan_step, "phase", plan_label,
                 status="error" if rounds == 0 else "done",
                 detail="未能生成可用计划" if rounds == 0 else "无需继续查询，开始作答")
        if rounds == 0:
            if _remaining(st) <= 0.5:
                st2 = {**st, "usage": usage}
                return {"usage": usage, "final_result": _timeout_result(st2)}
            return {"usage": usage, "failed": True}
        return {"usage": usage, "phase": "compose", "plan": None, "base_msgs": None}
    plan, plan_msgs, raw_plan = p
    plan_detail = _plan_summary(plan)
    if plan["kind"] == "reply" and rounds == 0 and st.get("task_hint") and not st.get("force_draft"):
        plan_detail = "识别为办事意图：先起草申请单，缺失项标注待补"
    _act_end(rid, plan_step, "phase", plan_label, detail=plan_detail)
    if plan["kind"] == "reply":
        if rounds == 0 and st.get("task_hint") and not st.get("force_draft"):
            # 办事意图：模型想反问缺失信息 → 不进入一问一答，强制下一轮只出草稿（缺的写待补）
            return {
                "usage": usage, "force_draft": True, "task_mode": True,
                "rounds": rounds + 1, "phase": "plan", "plan": None,
                "plan_msgs": None, "base_msgs": None, "step_idx": 0,
                "exec_from": len(st.get("executed") or []),
            }
        if rounds == 0:
            ans = plan["reply"].strip()
            if not ans:
                return {"usage": usage, "failed": True}
            _emit_step(rid, f"answer-{rounds}", "answer", "done", "生成回答")
            return {"usage": usage, "final_result": {
                "answer": ans, "turn_items": [], "mode": "plan-execute-reply", "usage": usage}}
        return {"usage": usage, "phase": "compose", "plan": None, "base_msgs": None}
    if plan["kind"] == "done":
        return {"usage": usage, "phase": "compose", "plan": None, "base_msgs": None}
    executed = st.get("executed") or []
    tm0 = st.get("task_mode")
    tm = bool(tm0) if tm0 is not None else bool(plan.get("task"))
    return {
        "usage": usage, "plan": plan, "plan_msgs": plan_msgs, "raw_plan": raw_plan,
        "rounds": rounds + 1, "step_idx": 0, "exec_from": len(executed),
        "phase": "exec", "force_compose": False,
        "task_mode": tm,
    }


def node_exec_one(st: GState) -> dict:
    rid = str(st.get("request_id") or "")
    _act_end(rid, "understand", "phase", "理解问题")
    plan = st.get("plan") or {}
    steps = plan.get("steps") or []
    idx = int(st.get("step_idx") or 0)
    if idx >= len(steps):
        return {"step_idx": idx}
    stp = steps[idx]
    executed = list(st.get("executed") or [])
    seen = {_step_key(e) for e in executed}
    if _step_key(stp) in seen:
        return {"step_idx": idx + 1}
    rem = _remaining(st)
    if rem <= 0.5:
        return {"force_compose": True}
    tool = str(stp.get("tool") or "")
    args = stp.get("args")
    label = _TOOL_ACTIVITY_LABELS.get(tool, tool or "工具")
    preview = _act_args(tool, args)
    act_id = f"tool-{len(executed)}-{idx}"
    _act_start(rid, act_id, "tool", label, tool=tool, detail=preview)
    try:
        if tool in _ACTION_NAMES:
            text = _local_action(tool, args, st["uid"]) or ""
        else:
            text = S._mcp_call(tool, args, st["uid"], timeout=min(90.0, rem)) or ""
        ok, summary, rows = _act_outcome(tool, text)
    except Exception as exc:  # noqa: BLE001
        _act_end(rid, act_id, "tool", label, tool=tool, status="error",
                 detail=f"{type(exc).__name__}: {exc}")
        raise
    done_detail = f"{preview} · {summary}" if preview and summary and summary != "完成" else summary
    _act_end(rid, act_id, "tool", label, tool=tool, status="done" if ok else "error",
             detail=done_detail, rows=rows)
    executed.append({"tool": tool, "args": args, "text": text,
                     "note": str(stp.get("note") or "").strip()[:120]})
    return {"executed": executed, "step_idx": idx + 1}


def node_stage_done(st: GState) -> dict:
    executed = st.get("executed") or []
    plan = st.get("plan") or {}
    rounds = int(st.get("rounds") or 0)
    exec_from = int(st.get("exec_from") or 0)
    new_exec = executed[exec_from:]
    errors = [e for e in new_exec if _error_of(e["text"])]
    perm = [e for e in errors if S._is_perm_error(_error_of(e["text"]))]
    if perm:
        ok_ones = [e for e in executed if not _error_of(e.get("text") or "")]
        if not ok_ones:
            ans = S._perm_answer(_error_of(perm[0]["text"]))
            return {"final_result": {
                "answer": ans, "turn_items": _items_of(executed),
                "mode": "plan-execute-denied", "usage": dict(st.get("usage") or _usage0())}}
        # 已经拿到部分结果：不整条否掉，继续/作答——回答里说明这一块没权限（别换写法硬试）
    task_mode = bool(st.get("task_mode"))
    if task_mode:
        made = any(e.get("tool") == "approval_create_draft" and not _error_of(e.get("text") or "")
                   for e in executed)
        if made:
            # task：草稿已出 → 不再规划/检索，直接 compose（拟稿后不该再多轮乱查）
            return {"plan": None, "base_msgs": None, "phase": "compose", "task_mode": True}
    more = bool(plan.get("more")) or bool(errors)
    force_draft = task_mode and rounds >= 1 and not st.get("force_draft")
    if ((not more) and not force_draft) or rounds >= _MAX_ROUNDS:
        return {"plan": None, "base_msgs": None, "phase": "compose"}
    follow = _stage_feedback(new_exec, [], plan.get("hint") or "", _MAX_ROUNDS - rounds)
    if perm:
        follow += ("\n注意：上面有步骤被权限拒绝了：不要换写法重试同一件事，也不要猜数；"
                   "作答时就说明这块当前账号没有权限，其余已有结果照常答。")
    if force_draft:
        follow += ("\n（本轮只允许调 approval_create_draft：依据上面拿到的结果出草稿；"
                   "缺的栏目写「待补」；不要再调检索/查询工具。）")
    base = list(st.get("plan_msgs") or []) + [
        {"role": "assistant", "content": st.get("raw_plan") or ""},
        {"role": "user", "content": follow},
    ]
    out = {"base_msgs": base, "plan": None, "plan_msgs": None, "phase": "plan"}
    if force_draft:
        out["force_draft"] = True
        out["task_mode"] = True
    return out


def node_compose(st: GState) -> dict:
    uid, q, sid = st["uid"], st["question"], st["sid"]
    rid = str(st.get("request_id") or "")
    executed = st.get("executed") or []
    usage = dict(st.get("usage") or _usage0())
    _act_end(rid, "understand", "phase", "理解问题")
    _act_start(rid, "compose", "phase", "组织回答")
    ans = _compose(uid, q, sid, executed, timeout=min(90.0, max(15.0, _remaining(st))), usage=usage)
    if not ans:
        _act_end(rid, "compose", "phase", "组织回答",
                 status="error", detail="生成回答超时或失败")
        if _remaining(st) <= 0.5:
            return {"usage": usage, "final_result": _timeout_result({**st, "usage": usage},
                                                                  "这次处理超时，没能生成最终答案；请稍后再试，或把问题拆小一点。")}
        return {"usage": usage, "failed": True}
    unverified = _ground_numbers(ans, executed)
    if unverified:
        fix = ("上一版回答里这些数字在工具结果里找不到：" + "、".join(unverified[:10])
               + "。请只使用步骤结果里出现的数字（或由它们直接相加/相除得到的数），"
               "找不到的删掉那句话；不要编数，也不要新查。")
        ans2 = _compose(uid, q, sid, executed, fix_note=fix,
                          timeout=min(90.0, max(10.0, _remaining(st))), usage=usage)
        if ans2:
            uv2 = _ground_numbers(ans2, executed)
            if len(uv2) <= len(unverified):
                ans, unverified = ans2, uv2
    rounds = int(st.get("rounds") or 0)
    mode = "plan-execute" if rounds <= 1 else f"plan-execute-stage{rounds}"
    _act_end(rid, "compose", "phase", "组织回答",
             detail=f"已生成回答（{len(executed)} 个查询步骤）")
    return {"usage": usage, "final_result": {
        "answer": ans, "turn_items": _items_of(executed), "mode": mode,
        "unverified": unverified, "usage": usage}}


def node_finalize(st: GState) -> dict:
    res = st.get("final_result")
    if res and res.get("answer"):
        _remember(st["uid"], st["sid"], st["question"], res["answer"], st.get("executed") or [])
    return {}


def route_plan(st: GState) -> str:
    if st.get("final_result") is not None or st.get("failed"):
        return "finalize"
    if st.get("phase") == "exec":
        return "exec_one"
    return "compose"


def route_after_exec(st: GState) -> str:
    if st.get("force_compose"):
        return "compose"
    steps = (st.get("plan") or {}).get("steps") or []
    if int(st.get("step_idx") or 0) < len(steps):
        return "exec_one"
    return "stage_done"


def route_after_stage(st: GState) -> str:
    if st.get("final_result") is not None:
        return "finalize"
    if st.get("phase") == "plan":
        return "plan"
    return "compose"


def route_after_compose(st: GState) -> str:
    if st.get("final_result") is not None or st.get("failed"):
        return "finalize"
    return "compose"


def build_graph(checkpointer=None):
    b = StateGraph(GState)
    b.add_node("plan", node_plan)
    b.add_node("exec_one", node_exec_one)
    b.add_node("stage_done", node_stage_done)
    b.add_node("compose", node_compose)
    b.add_node("finalize", node_finalize)
    b.add_edge(START, "plan")
    b.add_conditional_edges("plan", route_plan, {"exec_one": "exec_one", "compose": "compose", "finalize": "finalize"})
    b.add_conditional_edges("exec_one", route_after_exec, {"exec_one": "exec_one", "stage_done": "stage_done", "compose": "compose"})
    b.add_conditional_edges("stage_done", route_after_stage, {"plan": "plan", "compose": "compose", "finalize": "finalize"})
    b.add_conditional_edges("compose", route_after_compose, {"compose": "compose", "finalize": "finalize"})
    b.add_edge("finalize", END)
    return b.compile(checkpointer=checkpointer if checkpointer is not None else InMemorySaver())


_GRAPH = None
_GRAPH_LOCK = threading.Lock()
_POOL = None


def _persistent_saver():
    """落盘 checkpointer：独立库 v5_langgraph（默认 5432，postgres trust）。
    可用 V5_CHECKPOINT_DSN 直接给连接串，或 V5_CHECKPOINT_DB / V5_PG_* 改目标。失败退回内存。"""
    global _POOL
    try:
        import psycopg
        from psycopg.conninfo import make_conninfo
        from psycopg.rows import dict_row
        from psycopg_pool import ConnectionPool
        from langgraph.checkpoint.postgres import PostgresSaver

        kw = {
            "user": os.environ.get("V5_PG_USER", "postgres"),
            "host": os.environ.get("V5_PG_HOST", "127.0.0.1"),
            "port": os.environ.get("V5_PG_PORT", "5432"),
        }
        pwd = os.environ.get("V5_PG_PASSWORD")
        if pwd:
            kw["password"] = pwd
        dsn = os.environ.get("V5_CHECKPOINT_DSN", "").strip()
        dbname = os.environ.get("V5_CHECKPOINT_DB", "v5_langgraph").strip() or "v5_langgraph"
        if not dsn:
            with psycopg.connect(dbname="postgres", connect_timeout=3, autocommit=True, **kw) as c:
                if not c.execute("select 1 from pg_database where datname=%s", (dbname,)).fetchone():
                    c.execute(f'CREATE DATABASE "{dbname}"')
            dsn = make_conninfo(dbname=dbname, **kw)
        pool = ConnectionPool(conninfo=dsn, max_size=4,
                              kwargs={"autocommit": True, "prepare_threshold": 0, "row_factory": dict_row},
                              open=True)
        _POOL = pool
        saver = PostgresSaver(pool)
        saver.setup()
        print("[checkpoint] PostgresSaver ready", flush=True)
        return saver
    except Exception as e:  # noqa: BLE001
        print("[checkpoint] PostgresSaver failed, fallback InMemorySaver:", type(e).__name__, str(e)[:200], flush=True)
        return InMemorySaver()


def graph():
    global _GRAPH
    if _GRAPH is None:
        with _GRAPH_LOCK:
            if _GRAPH is None:
                _GRAPH = build_graph(_persistent_saver())
    return _GRAPH


def _state(config: dict):
    try:
        return graph().get_state(config)
    except Exception:  # noqa: BLE001
        return None


def run(uid: str, question: str, web_sid: str, request_id: str | None = None,
        mode: str | None = None, on_activity=None) -> dict | None:
    """mode：'task' 强制当办事（前端/调用方可显式传）；'query' 强制只当问答；None=自动（规则命中就 task）。"""
    rid = str(request_id or ("plan-" + uuid.uuid4().hex[:12]))
    _LOG_RID.set(rid)
    S.set_request_id(rid)
    config = {"configurable": {"thread_id": rid}}
    mode = str(mode or "").strip().lower()
    if mode not in ("task", "query"):
        mode = None
    auto_task = mode is None and _looks_like_task(question)
    tm_init = True if (mode == "task" or auto_task) else (False if mode == "query" else None)
    init: GState = {
        "request_id": rid, "uid": str(uid), "question": question, "sid": str(web_sid),
        "started_ts": time.time(), "usage": _usage0(), "executed": [],
        "plan": None, "plan_msgs": None, "raw_plan": "", "exec_from": 0, "step_idx": 0,
        "rounds": 0, "phase": "plan", "base_msgs": None, "force_compose": False, "failed": False,
        "final_result": None, "task_mode": tm_init, "task_hint": bool(mode == "task" or auto_task),
    }
    try:
        snap = _state(config)
        vals = getattr(snap, "values", None) or {}
        pending = getattr(snap, "next", None) or ()
        if vals.get("final_result") and not pending:
            return vals.get("final_result")             # 同一个 requestId 已完成：回缓存
        _act_begin(rid, on_activity)
        _act_start(rid, "understand", "phase", "理解问题")
        try:
            if pending and vals:
                # 上次在节点中途被杀/异常：从 checkpoint 续跑（不重跑已完成步骤）
                _log(f"plan_graph resume: {rid} next={pending} steps={len(vals.get('executed') or [])}")
                out = graph().invoke(None, config)
            else:
                out = graph().invoke(init, config)
        finally:
            _act_finish(rid)
    except Exception as e:  # noqa: BLE001
        _log(f"plan_graph error: {type(e).__name__}: {e}")
        return None
    res = (out or {}).get("final_result")
    if not res:
        _log(f"plan_graph fail: q={(question or '')[:60]}")
        return None
    return res
