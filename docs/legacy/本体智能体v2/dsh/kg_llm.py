# -*- coding: utf-8 -*-
"""LLM 兜底层：NL→SQL（五道闸 + 可重试）。

从 main.py 拆出（单文件 3200 行已到维护极限）。
"""
from __future__ import annotations

import contextvars
import json
import os
import re
import sqlite3
import time
import urllib.request
from collections import defaultdict
from datetime import date, datetime
from pathlib import Path
from typing import Any
from .kg_config import (DISPLAY_RULES, ROLE_CONFIG, _has_explicit_time, _load_cfg,
                        metric_for, visible_types)
from .kg_store import DB_PATH, get_db


_LLM_CFG: dict | None = None
_SQL_FORBIDDEN = re.compile(
    r"\b(insert|update|delete|drop|alter|attach|detach|pragma|vacuum|create|"
    r"replace|trigger|begin|commit|rollback)\b", re.I)
_SQL_ALLOWED_TABLES = ("object_instance", "relation_instance")


def _llm_key() -> str:
    """key 的解析顺序（都不会被复制进代码库）：
       1. 环境变量 KG_LLM_KEY
       2. ai企业/.env 的 DEEPSEEK_API_KEY（如果团队往里填了）
       3. 本机 DSH 凭据 ~/.dsh/.credentials.yaml（DeepSeek 中转站，运行时只读）
    """
    k = os.environ.get("KG_LLM_KEY", "").strip()
    if k:
        return k
    envp = Path(__file__).resolve().parent.parent / ".env"
    if envp.exists():
        for line in envp.read_text(encoding="utf-8", errors="replace").splitlines():
            line = line.strip()
            if line.startswith("DEEPSEEK_API_KEY="):
                v = line.split("=", 1)[1].strip().strip('"').strip("'")
                if len(v) > 10:
                    return v
    cred = Path.home() / ".dsh" / ".credentials.yaml"
    if cred.exists():
        m = re.search(r"DEEPSEEK_API_KEY:\s*(\S+)",
                      cred.read_text(encoding="utf-8", errors="replace"))
        if m:
            return m.group(1).strip()
    return ""


def llm_config() -> dict:
    global _LLM_CFG
    if _LLM_CFG is not None:
        return _LLM_CFG
    # 地址/模型来自 dsh/config/llm.json（可入库，不含密钥）
    j = _load_cfg("llm.json", {}) or {}
    cfg = {
        "enabled": os.environ.get("KG_LLM_ENABLED", "1") != "0",
        "base": os.environ.get("KG_LLM_BASE") or j.get("base", ""),
        "model": os.environ.get("KG_LLM_MODEL") or j.get("model", ""),
        "key": _llm_key(),
        "timeout": float(os.environ.get("KG_LLM_TIMEOUT") or j.get("timeout") or 30),
        "max_tokens": int(os.environ.get("KG_LLM_MAX_TOKENS")
                          or j.get("max_tokens") or 800),
    }
    _LLM_CFG = cfg
    return cfg


def _llm_chat(messages: list[dict], timeout: float | None = None) -> str | None:
    """零依赖调用 OpenAI 兼容 /chat/completions。失败返回 None，不抛。"""
    cfg = llm_config()
    if not (cfg["enabled"] and cfg["base"] and cfg["key"]):
        return None
    body = json.dumps({
        "model": cfg["model"],
        "messages": messages,
        "temperature": 0,
        "max_tokens": cfg["max_tokens"],
    }).encode("utf-8")
    req = urllib.request.Request(
        cfg["base"].rstrip("/") + "/chat/completions", data=body, method="POST")
    req.add_header("Content-Type", "application/json")
    req.add_header("Authorization", "Bearer " + cfg["key"])
    try:
        with urllib.request.urlopen(req, timeout=timeout or cfg["timeout"]) as r:
            data = json.loads(r.read().decode("utf-8", errors="replace"))
        return (data.get("choices") or [{}])[0].get("message", {}).get("content")
    except Exception:
        return None


def _validate_sql(sql: str, role: str) -> str | None:
    """四道闸里的 2/3/4：返回清洗后的 SQL，不合规返回 None。"""
    if not sql:
        return None
    s = sql.strip().rstrip(";").strip()
    if ";" in s:                       # 禁止多语句
        return None
    if not re.match(r"(?is)^(select|with)\b", s):
        return None
    if _SQL_FORBIDDEN.search(s):
        return None
    low = s.lower()
    if "sqlite_master" in low or "sqlite_schema" in low:
        return None
    # 表白名单：FROM / JOIN 后面出现的标识符都必须允许
    for m in re.finditer(r"(?is)\b(?:from|join)\s+([a-z_][a-z0-9_]*)", s):
        if m.group(1).lower() not in _SQL_ALLOWED_TABLES:
            return None
    # 角色注入：必须能证明"只查了当前角色可见的类型"
    # 优先看 object_type 的字面量过滤；没有字面量则要求结果带 object_type 列（行级过滤兜底）
    vis = visible_types(role)
    lits = _type_literals(s)
    if lits:
        if any(t not in vis for t in lits):
            return None
    elif "object_type" not in low:
        return None
    # 强制 LIMIT
    lm = re.search(r"(?is)\blimit\s+(\d+)", s)
    if lm:
        if int(lm.group(1)) > 200:
            s = re.sub(r"(?is)\blimit\s+\d+", "LIMIT 200", s)
    else:
        s += " LIMIT 50"
    return s


def _type_literals(sql: str) -> list[str]:
    """抠出 `object_type = 'x'` / `object_type IN ('x','y')` 里的类型字面量。

    必须精确匹配：早先版本用 `object_type\\s*(?:=|in)\\s*\\(?([^)\\n]{0,400})`
    会把后面的 `'$.year'` 一起吞掉，导致合法 SQL 被当成越权查询拦下。
    """
    out: list[str] = []
    for m in re.finditer(r"(?is)object_type\s*=\s*'([^']+)'", sql):
        out.append(m.group(1))
    for m in re.finditer(r"(?is)object_type\s+in\s*\(([^)]*)\)", sql):
        out += re.findall(r"'([^']+)'", m.group(1))
    return out


_FIELD_CACHE: dict[str, set[str]] = {}


def _type_fields(otype: str) -> set[str]:
    """某类型真实出现过的 properties 键（采样 30 行足够覆盖）"""
    if otype in _FIELD_CACHE:
        return _FIELD_CACHE[otype]
    keys: set[str] = set()
    con = get_db()
    try:
        rows = con.execute(
            "SELECT properties FROM object_instance WHERE object_type=? "
            "AND properties IS NOT NULL LIMIT 30", (otype,)).fetchall()
        for r in rows:
            try:
                keys |= set(json.loads(r["properties"] or "{}").keys())
            except Exception:
                pass
    finally:
        con.close()
    _FIELD_CACHE[otype] = keys
    return keys


def _unknown_fields(sql: str) -> tuple[list[str], set[str]]:
    """LLM 爱瞎造字段（把 severity 写成 risk_level）。这里校验 $.xxx 是否真实存在。"""
    allowed: set[str] = set()
    for t in _type_literals(sql):
        allowed |= _type_fields(t)
    bad = [m.group(1) for m in re.finditer(r"\$\.(\w+)", sql)
           if allowed and m.group(1) not in allowed]
    return bad, allowed


def _exec_sql_readonly(sql: str, params: tuple = ()) -> list[dict]:
    con = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in con.execute(sql, params).fetchall()]
    except Exception:
        return []
    finally:
        con.close()


BUSINESS_HINTS = ("经营", "生意", "情况", "水平", "稳定", "流动", "怎么样",
                  "如何", "表现", "整体", "近况")
DOMAIN_WORDS = ("公司", "企业", "业务", "团队", "人员", "客户", "员工", "项目",
                "合同", "营收", "收入", "利润", "成本", "模型", "数据", "产品",
                "部门", "订单", "风险")


def _llm_anchor(parsed: dict) -> bool:
    """有问题锚点才值得问模型；'今天天气怎么样' 不许触发 LLM。

    除了实体/类型/指标，也放行"口语化的业务问法"（公司经营得怎么样、
    人员流动情况）——它们抽不到类型词，但明确在问业务，不放开就永远答不了。
    要求**同时**命中业务措辞与领域词，避免"今天天气怎么样"误触发。
    """
    q = parsed.get("question") or ""
    if (parsed.get("named") or parsed.get("type_hint") or metric_for(q)):
        return True
    return (any(h in q for h in BUSINESS_HINTS)
            and any(w in q for w in DOMAIN_WORDS))


def _sample_fields(otypes: list[str], per_type: int = 1) -> str:
    """给 LLM 看真实字段名，否则它会瞎猜 revenue / amount 这类不存在的列。"""
    lines = []
    con = get_db()
    try:
        for t in otypes:
            r = con.execute(
                "SELECT properties FROM object_instance WHERE object_type=? "
                "AND properties IS NOT NULL LIMIT ?", (t, per_type)).fetchone()
            if not r:
                continue
            try:
                keys = list(json.loads(r["properties"] or "{}").keys())
            except Exception:
                continue
            if keys:
                lines.append(f"  {t}: properties 键 = {keys}")
    finally:
        con.close()
    return "\n".join(lines)


PLANNER_FEWSHOT = """示例（照「关系怎么连」的思路写，字段名用上面的真实字段，不要照抄示例）：
1) 哪些模型用了某类数据集
{"sql": "SELECT m.object_type, m.object_id, m.name FROM object_instance d JOIN relation_instance u ON u.to_type='dataset' AND u.to_id=d.object_id AND u.relation_type='uses' JOIN relation_instance t ON t.from_id=u.from_id AND t.relation_type='trains' AND t.to_type='model' JOIN object_instance m ON m.object_type='model' AND m.object_id=t.to_id WHERE d.object_type='dataset' AND d.name LIKE '%语料%' LIMIT 50"}
2) 某客户的订单买了哪些产品
{"sql": "SELECT DISTINCT p.object_type, p.object_id, p.name FROM object_instance c JOIN relation_instance rc ON rc.to_type='customer' AND rc.to_id=c.object_id AND rc.relation_type='for' JOIN relation_instance rl ON rl.from_id=rc.from_id AND rl.relation_type='includes' JOIN object_instance p ON p.object_type='product' AND p.object_id=rl.to_id WHERE c.object_type='customer' AND json_extract(c.properties,'$.name') LIKE '%字节跳动%' LIMIT 50"}
3) 因某竞品丢单的商机
{"sql": "SELECT object_type, object_id, json_extract(properties,'$.stage') AS stage FROM object_instance WHERE object_type='opportunity' AND json_extract(properties,'$.competition')='阿里云' AND json_extract(properties,'$.stage')='丢单' LIMIT 20"}
"""


def _llm_prompt(question: str, role: str, parsed: dict) -> list[dict]:
    vis = sorted(visible_types(role))
    labels = DISPLAY_RULES.get("labels", {}) or {}
    schema = (
        "object_instance(object_type TEXT, object_id TEXT, name TEXT, "
        "properties TEXT /*JSON*/, effective_from TEXT 'YYYY-MM-DD', permission_level TEXT)\n"
        "relation_instance(from_type TEXT, from_id TEXT, to_type TEXT, to_id TEXT, relation_type TEXT)\n"
        "注意：实体中文名多在 json_extract(properties,'$.name')；金额/数量字段是字符串，"
        "需 CAST(json_extract(properties,'$.字段') AS REAL)。"
    )
    types_desc = "、".join(f"{t}({labels.get(t, t)})" for t in vis)
    # 关键：把所有类型词都喂进去，不能只给第一个。
    # "各类风险等级的客户数量" 里 customer 排在 customer_risk 前面，
    # 早先只取 type_hint 就只给了客户字段，模型看不到 severity，只能 give_up。
    focus: list[str] = [e["type"] for e in (parsed.get("type_words") or [])
                        if e["type"] in vis and e.get("kind") == "type_word"]
    focus += [e["type"] for e in (parsed.get("named") or []) if e["type"] in vis]
    spec = metric_for(question)
    if spec and spec[1].get("object_type") in vis:
        focus.append(spec[1]["object_type"])
    if "revenue_monthly" in vis:
        focus.append("revenue_monthly")
    focus = list(dict.fromkeys(focus))[:5]
    field_hint = _sample_fields(focus)
    sys_msg = (
        "你是只读 SQL 生成器。只输出一个 JSON 对象，不要解释、不要代码块。\n"
        f"库结构：\n{schema}\n"
        f"当前角色 {role} 可访问的 object_type：{types_desc}\n"
        + (f"真实字段样例（只能用这里列出的键，禁止新造字段名）：\n{field_hint}\n"
           if field_hint else "")
        + PLANNER_FEWSHOT
        + '输出格式：{"sql": "SELECT ..."} 或 {"give_up": true}。\n'
        "硬性要求：单条 SELECT；只能查 object_instance / relation_instance；"
        "WHERE 里必须用 object_type = '类型' 或 object_type IN (...) 限定类型；"
        "必须带 LIMIT（<=50）；不要写权限过滤条件。\n"
        "正确性要求（很重要）：\n"
        "  · 能单表查完就不要 JOIN；\n"
        "  · 必须 JOIN 时一律用 LEFT JOIN —— 用 INNER JOIN 会静默丢掉"
        "关联对象缺失的行，统计结果会偏小；\n"
        "  · 计数口径写清楚：COUNT(*) 是记录数，COUNT(DISTINCT x) 是去重数，别混用。\n"
        f"回答风格要求：{ROLE_CONFIG[role]['system_prompt']}"
    )
    return [{"role": "system", "content": sys_msg},
            {"role": "user", "content": question}]


def llm_fallback(question: str, role: str, parsed: dict) -> dict | None:
    """NL→SQL 兜底。成功返回结果字典，失败返回 None（调用方保持"没找到"）。

    可重试的情况（最多 KG_LLM_ATTEMPTS 次，总预算 KG_LLM_BUDGET 秒）：
      · 返回空 / 不是 JSON      → 让它"只输出 JSON"
      · give_up                 → 告诉它"字段可能就在上面，别放弃"
      · 造了不存在的字段        → 把真实字段回喂，让它重写
    不可重试：SQL 过不了闸门（越权/写操作）—— 直接终止，不跟策略绕。
    """
    if not _llm_anchor(parsed):
        return None
    cfg = llm_config()
    max_attempts = int(os.environ.get("KG_LLM_ATTEMPTS") or 3)
    budget = float(os.environ.get("KG_LLM_BUDGET") or 25.0)
    started = time.time()

    messages = _llm_prompt(question, role, parsed)
    vis = visible_types(role)

    for attempt in range(max_attempts):
        if time.time() - started > budget:
            return None
        raw = _llm_chat(messages)
        if not raw:
            messages = messages + [{"role": "user", "content": "上一次没有返回内容，请直接输出 JSON。"}]
            continue
        m = re.search(r"\{.*\}", raw, re.S)
        if not m:
            messages = messages + [
                {"role": "assistant", "content": raw[:800]},
                {"role": "user", "content": "只输出一个 JSON 对象，不要解释、不要代码块。"}]
            continue
        try:
            plan = json.loads(m.group(0))
        except json.JSONDecodeError:
            messages = messages + [
                {"role": "assistant", "content": raw[:800]},
                {"role": "user", "content": "JSON 解析失败，请输出合法 JSON。"}]
            continue

        if plan.get("give_up") or not plan.get("sql"):
            messages = messages + [
                {"role": "assistant", "content": raw[:800]},
                {"role": "user", "content":
                    "不要放弃。上面列出的类型和真实字段里一定有可用的组合，"
                    "请给出最可能正确的一条 SELECT（单表也可以）。"}]
            continue

        bad, allowed = _unknown_fields(plan["sql"])
        if bad:
            messages = messages + [
                {"role": "assistant", "content": raw[:1500]},
                {"role": "user", "content":
                    f"字段 {bad} 在该对象类型里不存在。真实可用字段只有：{sorted(allowed)}。"
                    "请只用这些键重新输出 JSON。"}]
            continue

        sql = _validate_sql(plan["sql"], role)
        if not sql:
            return None          # 闸门拒绝 = 策略问题，不再重试
        rows = _exec_sql_readonly(sql)
        if rows and "object_type" in rows[0]:
            # 行级角色过滤（SQL 已经过类型字面量校验，这里是双保险）
            rows = [r for r in rows if str(r["object_type"]) in vis]
        if not rows:
            return None

        cols = [k for k in rows[0].keys() if k != "properties"]
        lines = [f"🤖 LLM 兜底（规则引擎未命中，已过只读/白名单/字段/行级权限校验）：共 {len(rows)} 行"]
        for r in rows[:10]:
            bits = [f"{k}={r[k]}" for k in cols[:4] if r.get(k) is not None]
            lines.append("  · " + "  ".join(bits))
        return {"success": True, "data": rows, "evidence": rows[:10],
                "llm_used": True, "llm_sql": sql, "llm_attempts": attempt + 1,
                "answer_override": "\n".join(lines)}
    return None


def llm_plan(question: str, role: str, parsed: dict) -> dict | None:
    """多步查询规划（P0）：让模型一次给出 1–3 条独立 SELECT，逐条过闸后合并结果。

    与 llm_fallback 的区别：
      · fallback 只允许一条 SQL；复杂问题常需要跨两张表分别查再对照
      · 这里允许 2–3 条，**每条都走同一套五道闸**，任一条不合规就整体放弃，
        绝不"先跑能跑的"——避免给出半截答案
      · 答案带每步用途与行数，用户能看出结论怎么来的
    """
    if not _llm_anchor(parsed):
        return None
    cfg = llm_config()
    if not (cfg["enabled"] and cfg["base"] and cfg["key"]):
        return None

    messages = _llm_prompt(question, role, parsed)
    messages[0]["content"] = messages[0]["content"].replace(
        '输出格式：{"sql": "SELECT ..."} 或 {"give_up": true}。',
        '输出格式：{"queries": [{"purpose": "这步要查什么", "sql": "SELECT ..."}]}'
        '（1–3 条，各自独立、不依赖上一步结果）；或 {"give_up": true}。')

    vis = visible_types(role)
    queries: list[dict] = []
    for attempt in range(2):
        raw = _llm_chat(messages)
        if not raw:
            return None
        m = re.search(r"\{.*\}", raw, re.S)
        if not m:
            return None
        try:
            plan = json.loads(m.group(0))
        except json.JSONDecodeError:
            return None
        if plan.get("give_up") or not plan.get("queries"):
            return None

        queries = plan["queries"][:3]
        bad = None
        for qspec in queries:
            sql = _validate_sql(qspec.get("sql") or "", role)
            if not sql:
                bad = ("闸门拒绝", (qspec.get("sql") or "")[:80])
                break
            f_bad, _allowed = _unknown_fields(sql)
            if f_bad:
                bad = ("字段不存在", f_bad)
                break
            qspec["_sql"] = sql
        if bad:
            if attempt == 0:
                messages = messages + [
                    {"role": "assistant", "content": raw[:1200]},
                    {"role": "user", "content":
                        f"上一条被拒：{bad}。请只用真实字段、单条 SELECT、"
                        "object_type 限定在可见范围内，重新输出 JSON。"}]
                continue
            return None
        break

    lines = [f"🧭 多步查询（{len(queries)} 步，均已过只读/白名单/字段/权限校验）："]
    all_rows: list[dict] = []
    steps: list[dict] = []
    for i, qspec in enumerate(queries, 1):
        rows = _exec_sql_readonly(qspec["_sql"])
        if rows and "object_type" in rows[0]:
            rows = [r for r in rows if str(r["object_type"]) in vis]
        if not rows:
            lines.append(f"  第{i}步「{qspec.get('purpose', '')}」：0 行")
            continue
        all_rows.extend(rows)
        cols = [k for k in rows[0].keys() if k != "properties"]
        lines.append(f"  第{i}步「{qspec.get('purpose', '')}」：{len(rows)} 行")
        for r in rows[:3]:
            bits = [f"{k}={r[k]}" for k in cols[:3] if r.get(k) is not None]
            lines.append("    · " + "  ".join(bits))
        steps.append({"purpose": qspec.get("purpose"), "sql": qspec["_sql"], "rows": len(rows)})

    if not all_rows:
        return None
    return {"success": True, "data": all_rows, "evidence": all_rows[:10],
            "llm_used": True, "llm_steps": steps,
            "answer_override": "\n".join(lines)}


CALIBER_NOTE_PREFIX = "⚠️ 口径提示："


def caliber_of(question: str) -> dict | None:
    """口径标签（A1 方案）：不重造数据，只把"这套数是哪个口径"说清楚。

    现状：revenue_monthly 1383 亿 vs contract 41.5 亿，差约 33 倍。
    两者都对，但混着加总就是错的 —— 所以命中带 strict_note 的指标时，
    答案后面必须挂一句口径提示。
    """
    hit = metric_for(question)
    if not hit:
        return None
    key, spec = hit
    note = spec.get("strict_note") or spec.get("note")
    if not note:
        return None
    return {"metric": key, "object_type": spec.get("object_type"), "note": note}


def score_confidence(parsed: dict, result: dict, answer: dict) -> tuple[float, list[str]]:
    """置信度 = 命中方式（主证据）+ 过滤强度 + 数据量，返回分数和理由。

    为什么不再用固定值：同样的 0.95，实体精确命中 和 模糊兜底命中 完全不是一回事。
    这里的每一分都能说出依据，前端把 basis 挂在 tooltip 上。
    """
    q = parsed.get("question") or ""
    data = result.get("data")
    basis: list[str] = []

    # 0 分档：拒绝 / 没找到
    if result.get("denied"):
        return 0.0, ["权限拒绝"]
    if not result.get("success") or answer.get("confidence") == 0:
        if parsed.get("pronoun_unresolved"):
            return 0.0, ["指代不明：问题里的代词没有对应对象"]
        return 0.0, ["图谱中未检索到"]

    # 主证据：按"来源可靠度"分三档。
    # 校准结论（98 条，见 dsh/calibrate_confidence.py）：
    #   原来 0.95 / 0.90 / 0.85 三档在难题样本上准确率分别是 78% / 83%，**没有区分度**，
    #   0.95 反而最虚。所以压平成一档 "规则确定性命中 = 0.85"，
    #   只保留真正有证据支持的两处区分：LLM/模糊兜底更低、拒答为 0。
    if result.get("llm_used"):
        conf, why = 0.55, "LLM 兜底生成（未校准到高置信）"
    elif result.get("fuzzy"):
        conf, why = 0.55, "模糊兜底（LIKE 撞上，非精确路由）"
    else:
        conf, why = 0.85, "规则确定性命中"
    basis.append(f"命中方式：{why}")

    if result.get("unhandled_constraint"):
        conf -= 0.20
        basis.append("降权：问句含数量条件，但当前只做了列举、没按条件过滤")

    tf = parsed.get("time_filter") or {}
    if result.get("fuzzy") is None and _has_explicit_time(q) and tf.get("year") and conf >= 0.85:
        conf += 0.03
        basis.append(f"加成：时间过滤 {tf.get('year')}"
                     + (f" {tf.get('quarter')}" if tf.get("quarter") else ""))
    if parsed.get("inherited", {}).get("pronoun_resolved"):
        conf -= 0.05
        basis.append("降权：实体由上一轮代词继承")

    n = len(data) if isinstance(data, list) else (1 if data else 0)
    if n:
        basis.append(f"数据量：{n} 行")

    return round(max(0.05, min(0.88, conf)), 2), basis
