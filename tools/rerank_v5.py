# -*- coding: utf-8 -*-
r"""V5 精排（cross-encoder）：问题 + 块一起过模型，判断「这条到底回没回答这个问题」。

粗排（向量/关键词/字面 + RRF）负责捞，精排负责排。模型是 V4 用过的
`BAAI/bge-reranker-v2-m3`（权重在 E:\项目\models\bge-reranker-v2-m3）。
默认按需触发（retrieve_v5.search(..., rerank="auto")）：粗排第一够突出就直接给。
"""
import os
import sys
import threading
from pathlib import Path

MODEL_DIR = os.environ.get("RERANK_MODEL") or str(
    Path(__file__).resolve().parent.parent.parent / "models" / "bge-reranker-v2-m3")
_CACHE: dict = {}
_LOCK = threading.Lock()      # 模型加载 + 推理；原来由 MCP 的 _search_lock 串行整条检索，现在只锁这一段


def _model():
    if not _CACHE:
        import torch
        from transformers import AutoModelForSequenceClassification, AutoTokenizer
        dev = "cuda" if torch.cuda.is_available() else "cpu"
        tok = AutoTokenizer.from_pretrained(MODEL_DIR, local_files_only=True)
        m = AutoModelForSequenceClassification.from_pretrained(
            MODEL_DIR, local_files_only=True).to(dev)
        m.eval()
        _CACHE.update({"tok": tok, "m": m, "torch": torch, "dev": dev})
    return _CACHE["tok"], _CACHE["m"], _CACHE["torch"], _CACHE["dev"]


def rerank(q: str, items: list[dict], top_k: int = 5,
           text_key: str = "text", batch: int | None = None) -> list[dict]:
    """返回按 rk（sigmoid 后的分，只在同一批内可比）排序的前 top_k 条。"""
    if not items:
        return []
    with _LOCK:
        tok, m, torch, dev = _model()
        if batch is None:
            batch = 4 if dev == "cuda" else 8
        out: list[dict] = []
        for i in range(0, len(items), batch):
            part = items[i:i + batch]
            pairs = [[q, (it.get(text_key) or "")[:1500]] for it in part]
            enc = tok(pairs, padding=True, truncation=True, max_length=512,
                      return_tensors="pt").to(dev)
            with torch.no_grad():
                logits = m(**enc).logits.view(-1)
            for it, s in zip(part, torch.sigmoid(logits).tolist()):
                out.append({**it, "rk": round(float(s), 4)})
    out.sort(key=lambda x: (-x["rk"], x["chunk_id"]))
    return out[:top_k]
