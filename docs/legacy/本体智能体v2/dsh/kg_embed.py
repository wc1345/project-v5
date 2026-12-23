# -*- coding: utf-8 -*-
"""kg_embed.py — embedding / rerank 通道（OpenAI 兼容）。

优先用 .env 的 EMBED_BASE_URL / EMBED_MODEL（当前为 SiliconFlow bge-m3，1024 维）。
不可用时抛 EmbeddingUnavailable，由调用方降级为纯关键词。
"""
from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class EmbeddingUnavailable(RuntimeError):
    pass


_CACHE: dict[str, list[float]] = {}


def _load_env() -> dict:
    env = dict(os.environ)
    p = ROOT / ".env"
    if p.exists():
        for line in p.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            env.setdefault(k.strip(), v.strip())
    return env


def config() -> dict:
    env = _load_env()
    return {
        "base": (env.get("EMBED_BASE_URL") or "").rstrip("/"),
        "key": env.get("EMBED_API_KEY") or "",
        "model": env.get("EMBED_MODEL") or "",
        "dim": int(env.get("EMBED_DIM") or 0),
        "use_dim": (env.get("EMBED_USE_DIM_PARAM") or "").lower() in ("1", "true", "yes"),
        "rerank_model": env.get("RERANK_MODEL") or "",
        "rerank": (env.get("RERANK_ENABLED") or "").lower() in ("1", "true", "yes"),
    }


def available() -> bool:
    c = config()
    return bool(c["base"] and c["key"] and c["model"])


def _post(url: str, key: str, payload: dict, timeout: int = 60) -> dict:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=body, method="POST")
    req.add_header("Authorization", "Bearer " + key)
    req.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def embed_texts(texts: list[str], batch: int = 32) -> list[list[float]]:
    c = config()
    if not (c["base"] and c["key"] and c["model"]):
        raise EmbeddingUnavailable("EMBED_* 未配置")
    out: list[list[float]] = []
    for i in range(0, len(texts), batch):
        chunk = texts[i:i + batch]
        payload = {"model": c["model"], "input": chunk}
        if c["use_dim"] and c["dim"]:
            payload["dimensions"] = c["dim"]
        last = None
        for attempt in range(3):
            try:
                res = _post(c["base"] + "/embeddings", c["key"], payload)
                data = sorted(res.get("data") or [], key=lambda d: d.get("index", 0))
                vecs = [d["embedding"] for d in data]
                if len(vecs) != len(chunk):
                    raise EmbeddingUnavailable(f"返回条数 {len(vecs)} != {len(chunk)}")
                out.extend(vecs)
                last = None
                break
            except Exception as e:  # noqa: BLE001
                last = e
                time.sleep(0.8 * (attempt + 1))
        if last is not None:
            raise EmbeddingUnavailable(f"embedding 失败：{last}")
        time.sleep(0.05)
    if out and c["dim"] and len(out[0]) != c["dim"]:
        raise EmbeddingUnavailable(f"维度 {len(out[0])} != EMBED_DIM {c['dim']}")
    return out


def embed_one(text: str) -> list[float]:
    cached = _CACHE.get(text)
    if cached is not None:
        return cached
    vec = embed_texts([text])[0]
    if len(_CACHE) < 512:
        _CACHE[text] = vec
    return vec


def rerank(query: str, docs: list[str], top_n: int | None = None) -> list[int] | None:
    """可选精排：返回按相关度排序的原始下标；未启用/失败返回 None。"""
    c = config()
    if not (c["rerank"] and c["rerank_model"] and c["base"] and c["key"]):
        return None
    payload = {"model": c["rerank_model"], "query": query, "documents": docs}
    if top_n:
        payload["top_n"] = top_n
    try:
        timeout = float(os.environ.get("RERANK_TIMEOUT", "30"))
        res = _post(c["base"] + "/rerank", c["key"], payload, timeout=timeout)
        rows = res.get("results") or []
        return [int(r["index"]) for r in sorted(rows, key=lambda x: -x.get("relevance_score", 0))]
    except (urllib.error.URLError, urllib.error.HTTPError, KeyError, ValueError, TimeoutError):
        return None
