# -*- coding: utf-8 -*-
"""按 uid 的每日模型用量记账 + 配额（默认只记账，不限制）。

用法：plan_graph 把一次请求里每次 _llm_ex 的 usage 累加进 result["usage"]，
server 在请求完成时调 record(uid, usage, request_id)。
存储：state/usage/YYYY-MM-DD.json —— {"date":..., "users": {uid: {prompt_tokens, completion_tokens,
      total_tokens, calls, requests, updatedAt}}}
配额：state/quotas.json —— {"*": 500000, "demo_sales": 100000}（uid -> 每日 total_tokens 上限；缺文件=不限）。
      环境变量 V5_QUOTA_ENFORCE=1 才真的拦（默认 0）；V5_DAILY_TOKEN_QUOTA 可当默认上限。
"""
from __future__ import annotations

import json
import os
import threading
import time
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
DIR = Path(os.environ.get("V5_USAGE_DIR", str(HERE / "state" / "usage")))
QUOTA_FILE = Path(os.environ.get("V5_QUOTA_FILE", str(HERE / "state" / "quotas.json")))
_LOCK = threading.Lock()


def today() -> str:
    return datetime.now().strftime("%Y-%m-%d")


def _file(day: str | None = None) -> Path:
    return DIR / f"{day or today()}.json"


def _load(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    except Exception:  # noqa: BLE001
        return {}


def _save(path: Path, data: dict) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + f".{os.getpid()}.{threading.get_ident()}.tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, path)
    except Exception:  # noqa: BLE001
        pass


def _num(d: dict, *keys: str) -> int:
    for k in keys:
        try:
            v = d.get(k)
            if v is not None:
                return int(v)
        except Exception:  # noqa: BLE001
            continue
    return 0


def record(uid: str, usage: dict | None, request_id: str = "") -> dict:
    """把一次请求的 usage 累加到该 uid 当天的账上；返回累加后的当日用量。"""
    u = usage if isinstance(usage, dict) else {}
    p = _num(u, "prompt_tokens", "input_tokens")
    c = _num(u, "completion_tokens", "output_tokens")
    t = _num(u, "total_tokens") or (p + c)
    calls = _num(u, "calls")
    day = today()
    path = _file(day)
    with _LOCK:
        data = _load(path)
        users = data.get("users") if isinstance(data.get("users"), dict) else {}
        key = str(uid)
        ent = users.get(key) if isinstance(users.get(key), dict) else {}
        ent["prompt_tokens"] = int(ent.get("prompt_tokens") or 0) + p
        ent["completion_tokens"] = int(ent.get("completion_tokens") or 0) + c
        ent["total_tokens"] = int(ent.get("total_tokens") or 0) + t
        ent["calls"] = int(ent.get("calls") or 0) + calls
        ent["requests"] = int(ent.get("requests") or 0) + 1
        ent["updatedAt"] = time.strftime("%Y-%m-%d %H:%M:%S")
        users[key] = ent
        data["date"] = day
        data["users"] = users
        _save(path, data)
        return dict(ent)


def get_usage(uid: str, day: str | None = None) -> dict:
    data = _load(_file(day))
    users = data.get("users") if isinstance(data.get("users"), dict) else {}
    ent = users.get(str(uid))
    if not isinstance(ent, dict):
        return {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0, "calls": 0, "requests": 0}
    return dict(ent)


def _limits() -> dict:
    data = _load(QUOTA_FILE)
    return data if isinstance(data, dict) else {}


def limit_for(uid: str) -> int | None:
    """该 uid 的每日 total_tokens 上限；没有配置返回 None（不限）。"""
    lim = _limits()
    raw = lim.get(str(uid), lim.get("*"))
    if raw is None:
        raw = (os.environ.get("V5_DAILY_TOKEN_QUOTA") or "").strip() or None
    try:
        v = int(raw) if raw is not None else None
        return v if v and v > 0 else None
    except Exception:  # noqa: BLE001
        return None


def enforced() -> bool:
    """配额是否真的限制（默认关：先做出来看数，不拦人）。"""
    return (os.environ.get("V5_QUOTA_ENFORCE", "0").strip().lower() in ("1", "true", "yes", "on"))


def status(uid: str, day: str | None = None) -> dict:
    used = get_usage(uid, day)
    limit = limit_for(uid)
    total = int(used.get("total_tokens") or 0)
    remaining = None if limit is None else max(0, limit - total)
    return {
        "date": day or today(),
        "uid": str(uid),
        "usage": used,
        "quota": {
            "limit": limit,
            "remaining": remaining,
            "exceeded": bool(limit is not None and total >= limit),
            "enforced": enforced(),
        },
    }


def should_block(uid: str) -> bool:
    """只有 V5_QUOTA_ENFORCE=1 且当天用量到上限才返回 True（默认不拦）。"""
    if not enforced():
        return False
    return bool(status(uid)["quota"]["exceeded"])
