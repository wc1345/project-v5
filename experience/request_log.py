# -*- coding: utf-8 -*-
"""请求台账：每个 requestId 一个 JSON（state/requests/<requestId>.json），记一次问答的状态与结果。

    pending（收到、还没开跑） → running → done / failed
    · 提交前先写 pending；跑完写 result / error；
    · 运行中更新 stage（轮询可看进度）；
    · 断线/重启后凭 requestId 用 GET /api/agent/result 取回来，不需要重新提问。
    原子写：先写 tmp 再 os.replace（中途被杀不会留半截 JSON）。
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
DIR = Path(os.environ.get("V5_BFF_REQUESTS", str(HERE / "state" / "requests")))
_LOCK = threading.Lock()
_PRUNE_DAYS = 7


def _path(rid: str) -> Path:
    safe = re.sub(r"[^A-Za-z0-9_.-]", "_", str(rid))[:120] or "r"
    return DIR / f"{safe}.json"


def _now() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


def load(rid: str) -> dict | None:
    p = _path(rid)
    try:
        return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None
    except Exception:  # noqa: BLE001
        return None


def save(rec: dict) -> None:
    rec["updatedAt"] = _now()
    with _LOCK:
        try:
            DIR.mkdir(parents=True, exist_ok=True)
            p = _path(rec["requestId"])
            tmp = p.with_name(p.name + f".{os.getpid()}.{threading.get_ident()}.tmp")
            tmp.write_text(json.dumps(rec, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, p)
        except Exception:  # noqa: BLE001
            pass


def create(rid: str, uid: str, web_session: str, question: str) -> dict:
    rec = {
        "requestId": rid, "uid": str(uid), "webSession": str(web_session), "question": question,
        "status": "pending", "stage": "", "detail": None,
        "yuxi": {"sessionId": None, "turnId": None},
        "idem": {},                       # 跨重启复用的 Idempotency-Key（create/event）
        "createdAt": _now(), "updatedAt": _now(),
        "result": None, "error": None,
    }
    save(rec)
    return rec


def update(rid: str, **fields) -> dict | None:
    rec = load(rid)
    if rec is None:
        return None
    rec.update(fields)
    save(rec)
    return rec


def prune(days: int = _PRUNE_DAYS) -> None:
    try:
        cut = time.time() - days * 86400
        for f in DIR.glob("*.json"):
            if f.stat().st_mtime < cut:
                f.unlink()
    except Exception:  # noqa: BLE001
        pass
