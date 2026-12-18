# -*- coding: utf-8 -*-
"""阶段 7c：别名证据的「语义」这一步（原来只做了编号/全名/索引实体）。

做法：
  候选词 = 文档块里 jieba 切出来、注册表里没有的词
           （≥2 字、带中文、无数字、出现在 ≥3 个块、且不在过半的块里）
  向量   = 候选词 和 注册表名字 都用 bge-m3 编码
  判定   = top1 相似度 ≥ 0.80 且 比 top2 高 0.03 才算（否则丢弃，宁缺勿错）
结果写进 alias_evidence：method='semantic'，带 score。

    python tools/semantic_alias.py --diagnose    # 只看判定，不写库
    python tools/semantic_alias.py               # 写入
"""
import argparse
import hashlib
import json
import os
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

os.environ.setdefault("HF_HUB_OFFLINE", "1")
os.environ.setdefault("TRANSFORMERS_OFFLINE", "1")

import numpy as np
import psycopg2

ROOT = Path(__file__).resolve().parent.parent
CACHE = ROOT / "data" / "v5" / "cache"
LOCAL_MODEL = ROOT / "models" / "bge-m3"
MODEL = os.environ.get("V5_EMBED_MODEL_PATH") or (str(LOCAL_MODEL) if (LOCAL_MODEL / "config.json").exists() else "BAAI/bge-m3")
BATCH = 32
THRESH = 0.80
MARGIN = 0.03
MIN_CHUNKS = 3
MAX_SHARE = 0.5       # 超过一半的块里都有的词，是常用词，不要

STOP = set("""我们 他们 你们 公司 项目 客户 系统 问题 需要 进行 可以 这个 那个 但是 因为 所以
情况 方面 相关 目前 现在 已经 应该 可能 同时 以上 以下 其中 通过 根据 以及 或者 如果 由于
一个 两个 多个 这些 那些 什么 怎么 为什么 不是 就是 还是 也是 都有 没有 只是 而已 而且
第四 第一 第二 第三 服务 业务 数据 管理 支持 完成 开始 结束 增加 减少 提升 下降 达到 超过""".split())

# 词性白名单/黑名单：动词、形容词当别名基本都错（"交付"→交付一部、"成功"→成功一组）
BAD_POS = {"v", "vd", "vn", "a", "ad", "an", "d", "p", "c", "u", "m", "q", "r", "t", "f", "y", "e", "o"}


def normalize(s):
    return re.sub(r"[\s\-·_（）()]", "", s).lower()


def is_subsequence_short(short, full):
    """short 是不是 full 抽字抽出来的（"美的"⊂"美的集团"，"电网"⊂"国家电网"）。"""
    a, b = normalize(short), normalize(full)
    if not a or len(a) > len(b):
        return False
    it = iter(b)
    return all(ch in it for ch in a)


def q(s):
    return '"' + s.replace('"', '""') + '"'


def load_names(cur):
    cur.execute("SELECT id, type, name FROM entity_registry WHERE name <> ''")
    rows = cur.fetchall()
    ids = [r[0] for r in rows]
    names = [r[2] for r in rows]
    types = [r[1] for r in rows]
    return ids, names, types


def encode(texts, tag=""):
    import torch
    from transformers import AutoModel, AutoTokenizer
    tok = AutoTokenizer.from_pretrained(MODEL, local_files_only=True)
    dev = "cuda" if torch.cuda.is_available() else "cpu"
    model = AutoModel.from_pretrained(MODEL, local_files_only=True).to(dev).eval()
    out = np.zeros((len(texts), 1024), dtype=np.float32)
    with torch.no_grad():
        for i in range(0, len(texts), BATCH):
            chunk = texts[i:i + BATCH]
            enc = tok(chunk, padding=True, truncation=True, max_length=64, return_tensors="pt").to(dev)
            v = model(**enc).last_hidden_state[:, 0]
            v = torch.nn.functional.normalize(v, p=2, dim=1)
            out[i:i + len(chunk)] = v.cpu().numpy()
            if i % (BATCH * 20) == 0:
                print(f"  编码{tag} {i}/{len(texts)}", flush=True)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--diagnose", action="store_true")
    a = ap.parse_args()

    import jieba
    jieba.load_userdict(str(ROOT / "data" / "v5" / "dict" / "user_dict.txt"))
    jieba.initialize()

    conn = psycopg2.connect(dbname="v5", user="postgres", host="127.0.0.1")
    cur = conn.cursor()
    ids, names, types = load_names(cur)
    name_set = set(names)
    print(f"注册表名字 {len(names)} 个")

    # ---- 候选词 ----
    cur.execute("SELECT chunk_id, text FROM v5_chunks")
    rows = cur.fetchall()
    total_chunks = len(rows)
    df = Counter()
    for _, text in rows:
        for tk in set(jieba.cut(text or "")):
            tk = tk.strip()
            if len(tk) < 2 or tk in name_set or tk in STOP:
                continue
            if not re.search(r"[\u4e00-\u9fa5]", tk) or re.search(r"\d", tk):
                continue
            df[tk] += 1
    cands = [t for t, n in df.items() if n >= MIN_CHUNKS and n / total_chunks <= MAX_SHARE]
    print(f"候选词 {len(cands)} 个（出现 ≥{MIN_CHUNKS} 个块、不超半数的块）")

    # ---- 编码（注册表名字缓存）----
    CACHE.mkdir(parents=True, exist_ok=True)
    h = hashlib.sha256(("|".join(names)).encode()).hexdigest()[:16]
    cache_file = CACHE / f"registry_names_{h}.npy"
    if cache_file.exists():
        name_vecs = np.load(cache_file)
        print("名字向量用缓存")
    else:
        print("编码注册表名字…")
        name_vecs = encode(names, "名字")
        np.save(cache_file, name_vecs)
    cand_vecs = encode(cands, "候选")

    # ---- 相似度 ----
    sims = cand_vecs @ name_vecs.T            # (Ncand, Nname)
    best1 = sims.argmax(axis=1)
    s1 = sims[np.arange(len(cands)), best1]
    tmp = sims.copy()
    tmp[np.arange(len(cands)), best1] = -1
    s2 = tmp.max(axis=1)

    # 数据里的枚举值（合同类型"交付"、状态"交付中"…）不能当别名
    SCHEMA = json.load(open(ROOT / "data" / "v5" / "schema" / "schema.json", encoding="utf-8"))
    enum_vals = set()
    for tn, meta in SCHEMA.items():
        for cn, m in meta.get("columns", {}).items():
            if m.get("type") == "enum":
                cur.execute(f'SELECT DISTINCT {q(cn)} FROM {q(tn)} WHERE {q(cn)} IS NOT NULL')
                enum_vals.update(str(r[0]).strip() for r in cur.fetchall())
    print(f"枚举值 {len(enum_vals)} 个（不进别名）")

    import jieba.posseg as pseg

    def acceptable(tk, nm):
        if tk in enum_vals:
            return False
        flags = [f for _, f in pseg.cut(tk)]
        if any(f in BAD_POS for f in flags):
            return False
        return is_subsequence_short(tk, nm)

    hits, rejected = [], []
    for i, tk in enumerate(cands):
        if s1[i] >= THRESH and (s1[i] - s2[i]) >= MARGIN:
            j = best1[i]
            if acceptable(tk, names[j]):
                hits.append((tk, ids[j], types[j], names[j], float(s1[i]), float(s1[i] - s2[i])))
            else:
                rejected.append((tk, types[j], names[j], float(s1[i])))
    print(f"被规则拦下 {len(rejected)} 条：", [(x[0], x[2][:12]) for x in rejected[:12]])

    print(f"\n判定通过 {len(hits)} 条（阈值 {THRESH}，间距 ≥{MARGIN}）")
    for tk, nid, tp, nm, sc, mg in sorted(hits, key=lambda x: -x[4])[:25]:
        print(f"   {tk:12s} → {tp:14s} {nm[:24]:26s} {sc:.3f}（间距 {mg:.3f}）")

    if a.diagnose:
        return 0

    # ---- 写库 ----
    cur.execute("ALTER TABLE alias_evidence ADD COLUMN IF NOT EXISTS score real")
    cur.execute("DELETE FROM alias_evidence WHERE method = 'semantic'")
    # 每条语义命中，挂到这个词出现过的块上（最多 5 个块，够溯源）
    cur.execute("SELECT chunk_id, text FROM v5_chunks")
    chunks = cur.fetchall()
    by_term = defaultdict(list)
    for cid, text in chunks:
        for tk in set(jieba.cut(text or "")):
            by_term[tk.strip()].append(cid)
    rows_ins = []
    seen = set()
    for tk, nid, tp, nm, sc, mg in hits:
        for cid in by_term.get(tk, [])[:5]:
            k = (tk, nid, "semantic", cid)
            if k in seen:
                continue
            seen.add(k)
            rows_ins.append((tk, nid, tp, "semantic", cid, cid, sc))
    from psycopg2.extras import execute_values
    execute_values(cur, "INSERT INTO alias_evidence (alias,node_id,type,method,evidence,chunk_id,score) "
                        "VALUES %s ON CONFLICT DO NOTHING", rows_ins, page_size=500)
    conn.commit()
    cur.execute("SELECT method, count(*), count(distinct alias) FROM alias_evidence GROUP BY 1 ORDER BY 2 DESC")
    print("写入后：", cur.fetchall())
    conn.close()


if __name__ == "__main__":
    sys.exit(main())
