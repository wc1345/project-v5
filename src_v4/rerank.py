r"""cross-encoder 精排（rerank）：把「问题 + 块」一起送进模型，让它直接判断配不配。

跟嵌入的区别，一句话说清：
    嵌入（bi-encoder）  问题和块各编码成一个向量，比余弦。快，但两边从没见过面。
    rerank（cross-encoder）问题和块拼在一起编码，模型能看见「这条材料到底回没回答这个问题」。
快的那路负责捞，准的这路负责排。所以顺序是先粗排 20 条，再精排到 5 条。

模型 `BAAI/bge-reranker-v2-m3`（2.29 GB，XLMRobertaForSequenceClassification，24 层）。
从 ModelScope 下的，不是 HuggingFace——hf.co 这台机器连不上，之前 vec_search 卡死就是
因为它去联那张网。权重落在 E:\项目\models\bge-reranker-v2-m3。

有卡就用卡（12-11 起）：20 条候选在 4060 上约 0.2 秒，CPU 上 4.2 秒。
没卡自动退回 CPU，效果一样只是慢；线上要不要跑它，看 search_v4.need_rerank 那道闸。

用法：
  python src_v4/rerank.py "RSK-0001 是什么"          # 粗排 20 → 精排 5，打印前后对比
"""
import os
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
ROOT = Path(__file__).resolve().parent.parent
MODEL_DIR = os.environ.get("RERANK_MODEL", r"E:\项目\models\bge-reranker-v2-m3")

_M = None


def _model():
    global _M
    if _M is None:
        import torch
        from transformers import AutoModelForSequenceClassification, AutoTokenizer
        # 有卡就上卡：12-11 换成 cu130 的 torch 之后，20 条候选 4.2s → 0.2s 左右。
        # 没卡（或 torch 是 CPU 版）就退回 CPU，跑得慢但跑得动。
        dev = "cuda" if torch.cuda.is_available() else "cpu"
        # local_files_only：权重已经落盘，别去联网问版本。这台机器连不上 hf.co，
        # 一问就卡到超时（12-10 vec_search 就是这么卡死的，同一个坑不踩第二次）。
        tok = AutoTokenizer.from_pretrained(MODEL_DIR, local_files_only=True)
        m = AutoModelForSequenceClassification.from_pretrained(
            MODEL_DIR, local_files_only=True).to(dev)
        m.eval()
        _M = (tok, m, torch, dev)
    return _M


def rerank(q: str, items: list[dict], top_k: int = 5,
           text_key: str = "text", batch: int | None = None) -> list[dict]:
    """按「问题-块」相关性重排，返回前 top_k，每项多一个 `rk`（0~1）。

    `rk` 是 sigmoid 后的分，只用于同一批内比较，跨查询不可比——
    跟 RRF 分一样，别拿它当「相关性百分比」跟人讲。

    batch 不传就按设备定：卡上 4，CPU 上 8。卡上小了反而快（12-11 量的，
    batch 4/8/16 分别是 0.37/0.52/0.80 秒），因为 padding 是按批内最长那条算的，
    批越大补齐越亏；CPU 那边是核不够，批大一点才摊得开。
    """
    if not items:
        return []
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
    out.sort(key=lambda x: -x["rk"])
    return out[:top_k]


if __name__ == "__main__":
    import search_v4
    q = " ".join(sys.argv[1:]) or "RSK-0001 是什么"
    coarse = search_v4.search(q, k=20, hybrid=True)
    print(f"【粗排 20 → 精排 5】{q}\n")
    print("--- 粗排前 5（混合检索的 RRF 分）---")
    for i, h in enumerate(coarse[:5], 1):
        print(f"{i}. rrf={h['score']:.5f} [{h['how']}] {h['doc_id']}")
    fine = rerank(q, coarse, top_k=5)
    print("\n--- 精排后 5（cross-encoder 的 rk 分）---")
    for i, h in enumerate(fine, 1):
        mark = "" if i <= 5 and h in coarse[:5] else "  ← 新进"
        print(f"{i}. rk={h['rk']:.4f} {h['doc_id']}{mark}")
