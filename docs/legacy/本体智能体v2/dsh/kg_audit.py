# -*- coding: utf-8 -*-
"""kg_audit.py — 运行时治理：问答审计日志（一次请求一行 JSONL）。

设计原则：
  · 默认开启，`KG_AUDIT=0` 关闭；目录由 `KG_AUDIT_DIR` 指定，默认 data/build/audit；
  · 只记元信息（路由 / 工具轨迹 / 证据计数 / 耗时 / 答案长度），
    不记答案正文，也不记任何 token、密钥；
  · 写盘失败一律吞掉：审计是旁路，不能影响问答主链路。
"""
from __future__ import annotations

import json
import os
import uuid
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DIR = ROOT / "data" / "build" / "audit"

# 字段名里出现这些词就不落盘，避免把凭据写进日志
_SENSITIVE_MARKS = ("token", "password", "passwd", "secret", "api_key", "apikey",
                    "authorization", "cookie")


def audit_enabled() -> bool:
    """`KG_AUDIT=0` 时关闭，默认开启。"""
    return os.environ.get("KG_AUDIT", "1") != "0"


def audit_dir() -> Path:
    """审计目录：`KG_AUDIT_DIR` 优先，否则项目根下 data/build/audit（自动创建）。"""
    d = Path(os.environ.get("KG_AUDIT_DIR") or DEFAULT_DIR)
    d.mkdir(parents=True, exist_ok=True)
    return d


def _mask_user(user: object) -> dict:
    """只保留可安全落盘的用户字段（去掉 token 之类的敏感键）。"""
    if not isinstance(user, dict):
        return {}
    out: dict = {}
    for k, v in user.items():
        key = str(k).lower()
        if any(m in key for m in _SENSITIVE_MARKS):
            continue
        if isinstance(v, (str, int, float, bool)) or v is None:
            out[str(k)] = v
    return out


def _tools_of(trace: object) -> list[dict]:
    """从 trace 里提取工具轨迹：[{tool, rows, ok, ms}]。"""
    items: list[dict] = []
    if not isinstance(trace, list):
        return items
    for rec in trace:
        if not isinstance(rec, dict):
            continue
        items.append({"tool": rec.get("tool"), "rows": rec.get("rows"),
                      "ok": rec.get("ok"), "ms": rec.get("ms")})
    return items


def _citations_of(evidence: object) -> int:
    """证据里属于文档引用的条数（id 以 DOC- 开头或带 doc_id）。"""
    n = 0
    if not isinstance(evidence, list):
        return n
    for ev in evidence:
        if not isinstance(ev, dict):
            continue
        if str(ev.get("id") or "").startswith("DOC-") or ev.get("doc_id"):
            n += 1
    return n


def _rows_of(res: object) -> int:
    """工具结果的条数（与 agent 的 _row_count 同口径）。"""
    if not isinstance(res, dict):
        return 0
    for key in ("items", "rows", "paths", "values", "citations", "nodes"):
        if key in res:
            return len(res.get(key) or [])
    return 1 if res.get("answer") else 0


def log_tool(role: str, tool: str, out: object, latency_ms: int,
             entry: str = "mcp") -> str:
    """记一条工具直调审计（MCP 没有问答上下文，只记元信息）。

    不记参数原文，避免把薪资、客户名等敏感条件落盘。
    """
    request_id = uuid.uuid4().hex[:16]
    try:
        if not audit_enabled():
            return request_id
        out = out if isinstance(out, dict) else {}
        rec = {
            "request_id": request_id,
            "ts": datetime.now().isoformat(timespec="seconds"),
            "entry": entry,
            "role": role,
            "tool": tool,
            "ok": not bool(out.get("error")),
            "error": str(out.get("error"))[:200] if out.get("error") else None,
            "rows": _rows_of(out),
            "latency_ms": latency_ms,
        }
        path = audit_dir() / f"{datetime.now().strftime('%Y-%m-%d')}.jsonl"
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except Exception:  # noqa: BLE001 —— 审计失败不能影响工具调用
        pass
    return request_id


def log_ask(user: dict, role: str, question: str, out: dict,
            latency_ms: int | None = None) -> str:
    """记一条问答审计，返回 request_id（16 位十六进制）。

    日志写入失败不影响返回值，也不向上抛异常。
    """
    request_id = uuid.uuid4().hex[:16]
    try:
        if not audit_enabled():
            return request_id
        out = out or {}
        route = out.get("route") or {}
        refused = bool(out.get("refused"))
        rec = {
            "request_id": request_id,
            "ts": datetime.now().isoformat(timespec="seconds"),
            "user": _mask_user(user),
            "role": role,
            "question": question,
            "entry": out.get("entry"),
            "plan": route.get("plan") or route.get("mode"),
            "answer_source": out.get("answer_source"),
            "steps": out.get("steps"),
            "tools": _tools_of(out.get("trace")),
            "refused": refused,
            "denied": bool(out.get("denied")),
            "confidence": out.get("confidence"),
            "citations": _citations_of(out.get("evidence")),
            "latency_ms": latency_ms if latency_ms is not None else out.get("elapsed_ms"),
            "answer_chars": len(out.get("answer") or ""),
        }
        if refused:
            rec["refused_reason"] = route.get("reason")
        path = audit_dir() / f"{datetime.now().strftime('%Y-%m-%d')}.jsonl"
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except Exception:  # noqa: BLE001 —— 审计失败不能影响问答
        pass
    return request_id
