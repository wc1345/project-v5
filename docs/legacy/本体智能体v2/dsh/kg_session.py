# -*- coding: utf-8 -*-
"""会话存储：进程内多轮上下文。

从 main.py 拆出（单文件 3200 行已到维护极限）。
"""
from __future__ import annotations

from typing import Any


_SESSIONS: dict[str, list[dict]] = {}
_SESSION_TURNS = 12      # 每会话保留轮数（1 轮 = user + assistant）
_SESSION_MAX = 300       # 最多同时保留的会话数


def session_history(session_id: str | None) -> list[dict]:
    if not session_id:
        return []
    return list(_SESSIONS.get(session_id, []))


def session_push(session_id: str | None, question: str, answer: str,
                 entities: list[dict] | None = None) -> None:
    if not session_id:
        return
    h = _SESSIONS.setdefault(session_id, [])
    h.append({"role": "user", "content": question})
    h.append({"role": "assistant", "content": (answer or "")[:800],
              "entities": [e for e in (entities or []) if e.get("kind") == "named"]})
    overflow = len(h) - _SESSION_TURNS * 2
    if overflow > 0:
        del h[:overflow]
    while len(_SESSIONS) > _SESSION_MAX:
        _SESSIONS.pop(next(iter(_SESSIONS)))


def session_reset(session_id: str | None) -> None:
    if session_id:
        _SESSIONS.pop(session_id, None)
