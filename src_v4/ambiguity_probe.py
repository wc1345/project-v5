# -*- coding: utf-8 -*-
"""分叉探测器：一道题到底有几个候选能回答它——不调模型，只读数。

为什么要有这个
--------------
12-11 出评测题时踩到一个坑：题面含糊（「部署 SOP 那个 PR 是谁审的」）时，
我拿金标硬标一个"正确答案"，等于我自己定了个别人不知道的标准。
后来又想「那让 agent 追问吧」——但「是不是真含糊」如果由模型判，
它检索回来 4 条就可能说「有歧义」，**唯一结论的题也会被拖进追问**，那就更糟。

所以判据落到数据上：
    问句 → 同一套检索 → 命中行的唯一键（PR#217 / CUST-001 / CT-2026-002 …）
         → 去重后还剩几个键？
         → 每个键那一行里，**问的那一格有没有值**？

    收敛到 1 个                   → unique，必答。追问算失败。
    ≥2 个且都真有值               → branch，该追问（列出来让人选）。
    ≥2 个但只有一个真有值         → unique，其余是空壳，必答。
    0 个                          → empty，答「查不到」。

「唯一键」是什么：图上和表里那些编号（PR#/CT-/RSK-/CUST-/EMP-/BUG-/FU-/JD-/AST-/YS-/FX-），
外加表里的姓名、客户名称。它就是「同一件事的那个名字」——两个候选键相同，就是同一件事。

这一层判定**不掺我的直觉**：我出题时的分类、评测里的分类，都以它打出来的为准。
要反驳它，就得改它的规则（键怎么认、槽位怎么认），不能改它的结论。

用法
----
    python src_v4/ambiguity_probe.py                    # 探 gold 里全部题
    python src_v4/ambiguity_probe.py --q "部署 SOP 那个 PR 是谁审的"
    python src_v4/ambiguity_probe.py --json data/v4/ambiguity_v4.json
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))

GOLD = ROOT / "data" / "v4" / "eval_gold_v4.json"

# ── 唯一键：认出「同一件事的名字」 ────────────────────────────────
KEY_PATTERNS = [
    r"PR#\d+",
    r"CT-\d{4}-\d{3}",
    r"RSK-\d{4}",
    r"CUST-\d{3}",
    r"EMP-\d{4}",
    r"BUG-\d{4}",
    r"FU-\d{4}",
    r"JD-\d{4}-\d{3}",
    r"AST-\d{4}",
    r"YS-\d{4}-\d{4}-\d{2}",
    r"FX-\d{4}-\d{4}",
]
# 表里没有编号的，用名字当键（客户名、姓名）。只在「键=值」这种格里认，
# 不然正文里出现的任何词都会被当成键。
NAME_FIELDS = ("客户名称", "姓名", "客户方", "签署人", "使用人", "主责销售", "客户成功负责人")

# ── 槽位词：问的是哪一格，以及那一格在行文里长什么样 ─────────────
# 一张小词表。认不出槽位就只报候选，不下结论（结论留空，等我看）。
SLOT_WORDS = [
    ("审核人", ["谁审", "谁评审", "审的", "审核人", "谁批"], ["审核", "要求修改", "评审"]),
    ("提交人", ["谁提交", "谁提的", "提交人", "提出"], ["提交", "→"]),
    ("金额", ["多少钱", "金额", "签了多", "合同额", "花了多"], ["金额", "万", "元"]),
    ("到期", ["到期", "什么时候结束", "截止"], ["到期", "结束日期", "至"]),
    ("文档量", ["文档量"], ["文档量"]),
    ("职级", ["职级"], ["职级"]),
    ("部门", ["部门", "哪个部门"], ["部门"]),
    ("延迟", ["延迟", "P95", "多少毫秒"], ["ms", "P95", "延迟"]),
    ("建议条数", ["几条建议", "建议条数"], ["条建议"]),
    ("负责人", ["谁负责", "负责人", "归谁管"], ["负责"]),
    ("状态", ["到哪一步", "什么状态", "处理到"], ["状态", "监控中", "进行中"]),
]


def pick_key(text: str) -> str:
    """一行只认**一个**身份键。

    第一版把行里出现的所有名字都算成候选（「签署人:陈屿」「客户名称:齐鲁重装」），
    一行就炸出四五个候选，于是每道题都像分叉。一行是哪一行，看它的主键，
    不是看它身上提到了谁。所以按优先级取一个，取到就停：
    PR 号 > 合同号 > 风险号 > 客户号 > 工号 > 缺陷号 > 跟进号 > JD > 资产 > 验收单 > 函件号 > 名字。
    """
    for pat in KEY_PATTERNS:
        m = re.search(pat, text or "")
        if m:
            return m.group(0)
    for f in NAME_FIELDS:
        m = re.search(rf"{f}\s*[=:：]\s*([^\s;；,，]+)", text or "")
        if m and 1 <= len(m.group(1)) <= 12:
            return f"{f}:{m.group(1)}"
    return ""


# 槽位 → 从一行里抠出那一格的取值。判分叉看的不是「命中几行」，
# 是「有几个不同的答案」——两行说的是同一件事（同一份合同的两处记录），
# 答案一样，那叫多份材料互证，不叫含糊。
SLOT_VALUE = {
    "审核人": [r"→\s*([^\s（(]+)"],
    "提交人": [r"(?:PR#\d+|RSK-\d+)\s+([^\s→（(]+)"],
    "金额": [r"金额[^0-9]{0,6}([\d.]+)\s*万", r"合同金额\s*([\d.]+)",
             r"([\d.]+)\s*万元"],
    "到期": [r"结束日期[=:：]?\s*([\d-]{8,10})", r"至\s*([\d-]{10})",
             r"到期于\s*([\d-]{10})"],
    "延迟": [r"(\d+)\s*ms", r"(\d+)\s*毫秒"],
    "建议条数": [r"(\d+)\s*条建议"],
    "文档量": [r"文档量[=:：]?\s*([\d.]+)"],
    "职级": [r"职级[=:：]?\s*([A-Za-z]+\d+)"],
    "部门": [r"部门[=:：]?\s*([^;；,，\s]+)"],
    "状态": [r"状态[=:：]?\s*([^;；,，\s]+)", r"status[=:：]?\s*([^;；,，\s]+)"],
    "负责人": [r"负责[=:：]?\s*([^\s;；,，]+)"],
}


def slot_value(text: str, slot: str) -> str:
    for pat in SLOT_VALUE.get(slot, []):
        m = re.search(pat, text or "")
        if m:
            return m.group(1).strip()
    return ""


def ids_in(q: str) -> list[str]:
    """问句里已经点名了的编号。点名了就必答，不许追问。"""
    out = []
    for pat in KEY_PATTERNS:
        out += re.findall(pat, q or "")
    return out


def slot_of(q: str) -> tuple[str, list[str]]:
    """问句 → (槽位名, 这一格在行里的样子)。认不出就是 ('', [])。"""
    best: tuple[int, str, list[str]] = (0, "", [])
    for name, q_words, row_hints in SLOT_WORDS:
        hit = sum(1 for w in q_words if w in q)
        if hit > best[0]:
            best = (hit, name, row_hints)
    return (best[1], best[2]) if best[0] else ("", [])


def field_filled(text: str, hints: list[str]) -> bool:
    return any(h in (text or "") for h in hints)


# 主题词：问句里「在说哪件事」的词。判分叉必须先按它把候选圈住，
# 不然检索回来的其他行（比如别的 PR）也会被算成候选——那是把唯一结论
# 误判成含糊，正好是他担心的事。
STOP = set("""谁 什么 多少 哪个 哪一 哪些 哪个的 怎么 怎么样 为什么 是不是 有没有 有没有人
的 了 是 有 没有 在 和 与 及 或 那 这个 那个 这份 那份 我 你 他 她 它 们 一下 一次 现在 目前
请问 帮 帮我 查 查一下 看 看看 说 讲 告诉 到 从 对 把 被 给 让 时候 时间 数据 情况 具体 相关""".split())


def topics_of(q: str, slot_hints: list[str]) -> list[str]:
    """问句 → 主题词（含中文二元组）。

    中文没有空格，「把向量检索的批量查询合到一起」整句是一个 token，
    拿整句去比行文本永远比不上。所以要切成二元组：向量、检索、批量、查询……
    带数字或 # 的（PR#192）不切——切出来的 #1、19 会在别的编号里到处命中。
    """
    s = re.sub(r"[，。、；：！？,.;:!?（）()「」【】]+", " ", q)
    out: list[str] = []

    def add(w: str) -> None:
        if w and w not in out:
            out.append(w)

    for tok in s.split():
        if not tok or len(tok) < 2:
            continue
        if any(x in tok for x in ("谁", "多少", "哪个", "什么")):
            continue
        if tok in slot_hints:
            continue
        if re.search(r"[#\d]", tok):
            add(tok)                      # 编号整条留着，不切
            continue
        if tok in STOP:
            continue
        add(tok)
        for i in range(len(tok) - 1):
            g = tok[i:i + 2]
            if g not in STOP and not any(x in g for x in ("的", "了", "是")):
                add(g)
    return out[:12]


def probe(q: str, role: str = "陈屿", doc: str = "", k: int = 12) -> dict:
    import tools_v4 as T

    d = T.tool_search(q, role, k=k)
    hits = d.get("hits") or []
    if doc:                                   # 有金标文档就先圈在这一份里
        same = [h for h in hits if h["doc"] == doc]
        hits = same or hits
    slot, hints = slot_of(q)
    topics = topics_of(q, hints)

    # 主题圈选：跟问句对得最上的那几行才算候选。阈值是**相对**的（最好那行的六成），
    # 不写死条数——写死就得每道题调一次，那又回到我的直觉上了。
    scored = []
    for h in hits:
        text = h.get("text") or ""
        score = sum(1 for t in topics if t in text)
        scored.append((score, h))
    best = max((s for s, _ in scored), default=0)
    need = max(2, -(-best * 3 // 5)) if topics else 0        # ceil(0.6*best)
    focused = [h for s, h in scored if s >= need] if topics else hits
    fallback = bool(topics) and not focused
    if fallback:
        focused = hits

    cand: dict[str, dict] = {}
    for h in focused:
        text = h.get("text") or ""
        key = pick_key(text)
        if key and key not in cand:
            val = slot_value(text, slot)
            cand[key] = {"key": key, "doc": h["doc"], "section": h.get("section", ""),
                         "text": text[:160], "value": val, "filled": bool(val)}
    keys = list(cand.values())
    live = [c for c in keys if c["filled"]]
    values = {c["value"] for c in live}
    named = ids_in(q)

    # 判定树（顺序不能换）：
    #   问句点了名            → 必答。点名了还问「你要哪个」是抬杠。
    #   ≥2 个候选、≥2 种取值  → 该追问：不同的事，各有各的答案。
    #   别的                  → 必答（只有一件，或者多份材料给的答案一样）。
    #   一个带键的行都没有    → empty：查不到，不是含糊。
    if named:
        verdict, why = "unique", f"问句里点了名（{'、'.join(named)}），必答"
    elif not keys:
        docs = {h["doc"] for h in hits}
        if len(docs) <= 1:
            # 材料就一份（API_Reference、营收对账单这种没有行编号的正文），
            # 谈不上分叉——那是「问的是一份文档里的段落」，不是「不知道问哪个」。
            verdict, why = "single", f"命中的只有 {next(iter(docs), '—')} 一份正文，不涉及分叉"
        else:
            verdict, why = "empty", f"命中 {len(docs)} 份材料，但一个行编号都没有，落不到具体一行"
    elif len(keys) >= 2 and len(values) >= 2:
        verdict = "branch"
        why = (f"{len(keys)} 个候选，答案有 {len(values)} 种（"
               + "、".join(sorted(values)[:5]) + "），题面指不出是哪个")
    elif len(keys) >= 2:
        verdict = "unique"
        why = (f"{len(keys)} 个候选，但答案只有 {next(iter(values)) if values else '一种'}"
               "——多份材料说的是同一件事")
    else:
        verdict, why = "unique", f"只有 1 个候选：{keys[0]['key']}" if keys else "—"
    if fallback and verdict == "branch":
        why += "（主题词没命中，候选是按整句检索算的，要人看一眼）"

    return {"q": q, "role": role, "slot": slot, "topics": topics, "verdict": verdict,
            "why": why, "n_candidates": len(keys), "n_live": len(live),
            "values": sorted(values), "named": named,
            "topic_fallback": fallback, "candidates": keys}


def main() -> int:
    ap = argparse.ArgumentParser(description="分叉探测器")
    ap.add_argument("--q", default="")
    ap.add_argument("--role", default="陈屿")
    ap.add_argument("--doc", default="")
    ap.add_argument("--json", default="")
    ap.add_argument("--gold", default=str(GOLD))
    a = ap.parse_args()

    if a.q:
        r = probe(a.q, a.role, a.doc)
        print(f"题：{r['q']}\n槽位：{r['slot'] or '（没认出来）'}\n"
              f"判定：{r['verdict']}　{r['why']}")
        for c in r["candidates"]:
            print(f"  · {c['key']:24s} {'有值' if c['filled'] else '　　'} {c['doc']}｜{c['section']}")
            print(f"      {c['text'][:90]}")
        return 0

    items = json.loads(Path(a.gold).read_text(encoding="utf-8"))
    rows = []
    for it in items:
        if it["kind"] == "permission":
            rows.append({**it, "verdict": "permission", "why": "权限题，不判分叉", "slot": "",
                         "n_candidates": 0, "n_live": 0, "candidates": []})
            continue
        r = probe(it["question"], it["asker"], it.get("doc", ""))
        r["id"] = it["id"]
        r["question"] = it["question"]
        rows.append(r)

    print(f"{'#':5s} {'判':10s} {'槽位':8s} 题")
    print("-" * 92)
    for r in rows:
        print(f"{r.get('id','—'):5s} {r['verdict']:10s} {r['slot'] or '—':8s} {r['question'][:44]}")
        if r["verdict"] == "branch":
            for c in r["candidates"]:
                if c["filled"]:
                    print(f"        ↳ {c['key']}（{c['section']}）")

    branch = [r for r in rows if r["verdict"] == "branch"]
    def n(v: str) -> int:
        return len([r for r in rows if r["verdict"] == v])
    print(f"\n必答 {n('unique')}｜不涉分叉 {n('single')}｜该追问 {len(branch)}｜"
          f"落不到行 {n('empty')}｜权限 {n('permission')}")
    if a.json:
        Path(a.json).write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"写到 {a.json}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
