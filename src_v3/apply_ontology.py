"""V3 · 把归并提案变成 ontology.json v1，并把抽取结果对到本体上。

输入：
  data/v3/merge_proposal.json   WorkBuddy 归并出来的提案（18 关系 / 10 实体类）
  data/v3/triples_raw.jsonl     368 条自由抽取

输出：
  data/v3/ontology.json         本体 v1（给人看、给后续脚本读）
  data/v3/triples_v1.jsonl      对上了本体的三元组

人改了三处半（记在 changelog 里）：
  1. 归因 ← 去掉「位置错误」：那是「配置遗漏」的描述，不是一个关系
  2. 发生于 ← 去掉「关账日」：那是时间点的名字，不是「于某时发生」
  3. 出处 ← 去掉「以实测为准」：那是取值优先级，不是来源
  4. 「待办」整类删掉：待补/待确认/待改/催办人，全是**文档的编辑状态**，不是公司事实
     （和抽取时把 TODO 当边是同一个毛病，进图只会污染）
  5. 与会 ← 去掉「请假」：请假是申请，不是与会

没进任何类的关系名，边不删，标成 OTHER —— 一条边至少说明「这两个东西有关系」，
但查询模板不会用它。要报这个比例。
"""
from __future__ import annotations

import argparse
import json
import re
from collections import Counter
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PROP = ROOT / "data" / "v3" / "merge_proposal.json"
RAW = ROOT / "data" / "v3" / "triples_raw.jsonl"
OUT_O = ROOT / "data" / "v3" / "ontology.json"
OUT_T = ROOT / "data" / "v3" / "triples_v1.jsonl"

# 英文类型名**不再有第三份真相**。
#
# 原来这里有一张 REL_EN / CLS_EN 写死的表（v1 手工那 18 类的中文→英文）。
# 12-09 16:32 它被模型的新类名打死（KeyError「载于」）；后来我把它降成兜底层，
# 可那样一来「这个名字叫什么」就有三处说了算：台账、提案、旧表。三处迟早不一致，
# 而且不一致的时候没有任何报错——图上的边悄悄换了个类型名，谁都不知道。
#
# 现在只有两处：**台账（定下来的，不许改）** 和 **提案（新来的，登记进台账）**。
# 都拿不到就停下报错，用 src_v3/backfill_en.py 补，不让它自己编一个名字。

# 人删掉的东西
DROP_REL_CLASSES = {"待办"}
DROP_MEMBERS = {"归因": {"位置错误"}, "发生于": {"关账日"}, "出处": {"以实测为准"}, "与会": {"请假"}}

CHANGELOG = [
    "v1 (2026-12-08)：由 merge_proposal.json 生成",
    "人工修正：归因 去掉「位置错误」（是描述不是关系）",
    "人工修正：发生于 去掉「关账日」（是时间点名不是关系）",
    "人工修正：出处 去掉「以实测为准」（是取值优先级不是来源）",
    "人工修正：删掉「待办」整类（待补/待确认/待改/催办人 = 文档编辑状态，不是公司事实）",
    "人工修正：与会 去掉「请假」（请假是申请不是与会）",
]


REG = ROOT / "data" / "v3" / "en_registry.json"


def load_registry() -> dict:
    """类名 → 英文类型名的台账。

    为什么要有它：图里的关系类型名一旦定了就不能变，重建图就是重写一遍边。
    增量跑的时候，同一个类名必须永远拿到同一个 en，不能跟着模型这次起的名走。
    只增不改：老条目一个字都不许动，改了就等于把图上的边悄悄换了个名字。
    """
    if REG.exists():
        d = json.loads(REG.read_text(encoding="utf-8"))
        d.setdefault("rel", {})
        d.setdefault("entity", {})
        return d
    return {"rel": {}, "entity": {}}


def save_registry(reg: dict) -> None:
    REG.write_text(json.dumps(reg, ensure_ascii=False, indent=2), encoding="utf-8")


def en_for(kind: str, target: str, given: str, reg: dict) -> tuple[str, str]:
    """取英文名，返回 (en, 来源)。

    **这不是三层策略，是两档 + 一条断言。**

    1. 台账里有 → 用它（老类不改名，增量时图里的边不用重建）
    2. 提案给了合法英文名 → 用它并登记

    两档都拿不到就返回空。**正常流程里永远走不到这儿**：类名和 en 是归并那一步
    一起产出的，induce_ontology 校验缺 en 会在提案落盘前就打回。
    会触发空返回的只有两种：手改提案忘填 en、或者跑 12-09 之前的旧文件。
    所以它不是第三档兜底，是写 ontology.json 之前的断言——没有名字的类不许落盘。
    """

    if target in reg[kind]:
        return reg[kind][target], "台账"
    g = (given or "").strip()
    if g and re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", g):
        reg[kind][target] = g
        return g, "提案"
    return "", ""


def main() -> int:
    ap = argparse.ArgumentParser(description="把归并提案落成本体，并产出归一后的三元组")
    ap.add_argument("--prop", default="", help="归并提案（默认 V3 的 merge_proposal.json）")
    ap.add_argument("--in", dest="inp", default="", help="原始三元组（默认 V3 的 triples_raw.jsonl）")
    ap.add_argument("--out-ontology", default="", help="本体写到哪（默认 V3 的 ontology.json）")
    ap.add_argument("--out-triples", default="", help="归一后的三元组写到哪（默认 V3 的 triples_v1.jsonl）")
    ap.add_argument("--registry", default="",
                    help="en 台账路径（默认 V3 的 en_registry.json）。"
                         "V4 会传一份自己从 V3 复制过来的，两边各记各的、互不改写")
    args = ap.parse_args()

    # 这几个常量被 load_registry()/save_registry() 和文件写入直接引用，改全局才生效
    global PROP, RAW, OUT_O, OUT_T, REG
    if args.prop:
        PROP = Path(args.prop)
    if args.inp:
        RAW = Path(args.inp)
    if args.out_ontology:
        OUT_O = Path(args.out_ontology)
    if args.out_triples:
        OUT_T = Path(args.out_triples)
    if args.registry:
        REG = Path(args.registry)

    if not PROP.exists():
        print(f"提案不存在：{PROP}")
        return 2
    if not RAW.exists():
        print(f"输入不存在：{RAW}")
        return 2

    prop = json.loads(PROP.read_text(encoding="utf-8"))

    rel_map: dict[str, str] = {}
    rel_en: dict[str, str] = {}
    classes = []
    reg = load_registry()
    missing: list[str] = []
    src_stat: Counter = Counter()
    for g in prop["rel"]:
        t = g["target"]
        if t in DROP_REL_CLASSES:
            continue
        members = [m for m in g["members"] if m not in DROP_MEMBERS.get(t, set())]
        if not members:
            continue
        en, how = en_for("rel", t, g.get("en"), reg)
        if not en:
            missing.append(f"关系类 {t!r}")
            continue
        src_stat[f"关系·{how}"] += 1
        for m in members:
            rel_map[m] = t
        rel_en[t] = en
        classes.append({
            "name": t,
            "en": en,
            "definition": g["definition"],
            "counterexample": g["counterexample"],
            "members": members,
            "status": "active",
        })

    cls_map: dict[str, str] = {}
    entities = []
    for g in prop["entity_type"]:
        en, how = en_for("entity", g["target"], g.get("en"), reg)
        if not en:
            missing.append(f"实体类 {g['target']!r}")
            continue
        src_stat[f"实体·{how}"] += 1
        for m in g["members"]:
            cls_map[m] = g["target"]
        entities.append({
            "name": g["target"],
            "en": en,
            "definition": g["definition"],
            "counterexample": g["counterexample"],
            "members": g["members"],
            "side": g.get("side", "both"),
            "status": "active",
        })

    # 重算 count（去掉的成员要减掉）
    raw = [json.loads(l) for l in RAW.read_text(encoding="utf-8").splitlines() if l.strip()]
    by_rel = Counter(r["rel"] for r in raw)
    for c in classes:
        c["count"] = sum(by_rel[m] for m in c["members"])

    # 要整条丢掉的原始关系名：被删的成员 + 被删掉的整类里的全部成员
    drop_rels: set[str] = set()
    for g in prop["rel"]:
        if g["target"] in DROP_REL_CLASSES:
            drop_rels |= set(g["members"])
        drop_rels |= DROP_MEMBERS.get(g["target"], set())

    out, stat = [], Counter()
    for r in raw:
        if r["rel"] in drop_rels:
            stat["dropped"] += 1
            continue
        rel_cls = rel_map.get(r["rel"])
        if rel_cls is None:
            stat["rel_other"] += 1
        out.append({
            # 表格边没有 chunk_id（它来自某一行，不是某一段），用 docId 兜住。
            # V4 的边还有 evidence_kind，一起带下去——校验器要靠它决定
            # 是去正文里搜这句话，还是认「文件名#row=N」这种行号。
            "chunk_id": r.get("chunk_id") or r.get("docId") or "",
            "docId": r.get("docId", ""),
            "head": r["head"],
            "head_id": r.get("head_id") or "",
            "head_cls": cls_map.get(r["head_type"], "未归类"),
            "rel": r["rel"],
            "rel_cls": rel_cls or "其他",
            "rel_en": rel_en.get(rel_cls, "OTHER"),
            "tail": r["tail"],
            "tail_id": r.get("tail_id") or "",
            "tail_cls": cls_map.get(r["tail_type"], "未归类"),
            "head_type_raw": r["head_type"],
            "tail_type_raw": r["tail_type"],
            "evidence": r.get("evidence", ""),
            **({"evidence_kind": r["evidence_kind"]} if r.get("evidence_kind") else {}),
        })
        if cls_map.get(r["head_type"]) is None or cls_map.get(r["tail_type"]) is None:
            stat["cls_other"] += 1

    # 版本和记录：增量落本体不能每次都自称 v1。
    # 读上一份本体，号 +1；changelog 接在上一份后面写——人工修正那几条也在里面，
    # 那是唯一记着「为什么把这个名字删了」的地方，不能覆盖掉。
    prev: dict = {}
    if OUT_O.exists():
        try:
            prev = json.loads(OUT_O.read_text(encoding="utf-8"))
        except Exception:
            prev = {}
    try:
        旧号 = int(str(prev.get("version") or "v0").lstrip("v"))
    except ValueError:
        旧号 = 0
    ver = f"v{旧号 + 1}"
    旧关系 = {r.get("name") for r in (prev.get("relations") or [])}
    新关系 = {r.get("name") for r in classes}
    旧实体 = {c.get("name") for c in (prev.get("classes") or [])}
    新实体 = {c.get("name") for c in entities}
    加关系 = sorted(新关系 - 旧关系)
    加实体 = sorted(新实体 - 旧实体)
    log = list(prev.get("changelog") or CHANGELOG)
    if prev:
        句 = f"{ver}（{datetime.now().strftime('%Y-%m-%d %H:%M')}）：增量落本体"
        if 加关系 or 加实体:
            句 += (f"，新增关系类 {('、'.join(加关系)) or '无'}"
                   f"；实体类 {('、'.join(加实体)) or '无'}")
        else:
            句 += "，无新增类名（提案沿用上一版）"
        log.append(句)

    ontology = {
        "version": ver,
        "created": datetime.now().strftime("%Y-%m-%d %H:%M"),
        "source": "merge_proposal.json（WorkBuddy 归并）+ 人工修正",
        "relations": classes,
        "classes": entities,
        "dropped_names": sorted(drop_rels),
        "dropped_rel_classes": sorted(DROP_REL_CLASSES),
        "unmerged_names": [u["name"] for u in prop.get("unmerged", [])],
        "changelog": log,
        "stats": {
            "triples_raw": len(raw),
            "triples_kept": len(out),
            "rel_other": stat["rel_other"],
            "cls_other": stat["cls_other"],
            "dropped": dict(stat),
        },
    }
    # 有类拿不到英文名就**一个字都不写**：写一半的本体比不写更难查，
    # 而且图那边会按缺类的那份建边，重建一次全是脏的。
    if missing:
        print(f"✗ 这些类拿不到英文名，本体没写：{missing}")
        print("  出口：python src_v3/backfill_en.py            # 看哪个缺")
        print("        python src_v3/backfill_en.py --set 载于=RECORDED_IN")
        print("        python src_v3/backfill_en.py --write    # 写回提案")
        print("  英文名定一次就不再改——改了等于把图上已有的边换个名字。")
        return 1

    OUT_O.write_text(json.dumps(ontology, ensure_ascii=False, indent=2), encoding="utf-8")
    with OUT_T.open("w", encoding="utf-8") as fh:
        for t in out:
            fh.write(json.dumps(t, ensure_ascii=False) + "\n")
    save_registry(reg)

    print(f"关系类 {len(classes)}（含 OTHER）｜实体类 {len(entities)}")
    print(f"边 {len(raw)} → 留 {len(out)}（删 {len(raw)-len(out)}）")
    print(f"  丢掉的关系名: {len(drop_rels)} 种，对应 {stat['dropped']} 条")
    print(f"  关系落到 OTHER: {stat['rel_other']}    端点落在「未归类」: {stat['cls_other']}")
    print(f"  en 来源: {dict(src_stat)}   台账 {REG.name} 现有 {len(reg['rel'])} 关系类 / {len(reg['entity'])} 实体类")
    # 同一个 en 挂到两个中文类名上 = 同一个类被拆成了两个。增量的时候最常见：
    # 上一轮叫「记载」，这一轮模型叫「载于」，两个类名、一个意思。
    # 不报出来，图上就会长出一对说不清的关系类型。
    for kind in ("rel", "entity"):
        rev: dict[str, list[str]] = {}
        for name, en in reg[kind].items():
            rev.setdefault(en, []).append(name)
        for en, names in rev.items():
            if len(names) > 1:
                print(f"  ⚠ 英文名 {en} 挂在多个类名上：{names} —— 可能是同一个类被拆开了")
    # 这几条手工修正绑在类名上（「待办」「归因」…）。换一份提案，类名一变就落空——
    # 落空时必须报出来，不然「修过的地方其实没生效」会被当成修好了。
    tgt = {g["target"] for g in prop["rel"]}
    for t in sorted(DROP_REL_CLASSES):
        print(f"  人工删类 {t!r}: {'命中' if t in tgt else '这份提案里没有这个类名，没生效'}")
    for t in sorted(DROP_MEMBERS):
        if t not in tgt:
            print(f"  人工删成员 {t!r}: 这份提案里没有这个类名，没生效")
    print(f"→ {OUT_O.name} / {OUT_T.name}")
    return 0


if __name__ == "__main__":
    main()
