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

# 关系 → Cypher 用的英文类型名（中文在 Cypher 里要反引号，模板会很难写）
#
# **这张表是 v1 遗留，不是主路径。** 增量的时候新实体、新关系会不断进来，
# 靠一张写死的表一定撑不住（12-09 16:32 就是这么崩的：模型出 20 类，类名「载于」
# 不在表里，KeyError 把第⑤步打死）。
# 现在取名的顺序是：台账 → 提案自己给的 en → 这张旧表 → 都没有就报错停下。
REL_EN = {
    "负责": "RESPONSIBLE",
    "记载": "RECORDED_IN",
    "出处": "SOURCED_FROM",
    "面向": "SERVES",
    "包含": "CONTAINS",
    "发生于": "OCCURRED_AT",
    "度量": "MEASURES",
    "归因": "ATTRIBUTED_TO",
    "处置": "REMEDIED_BY",
    "禁用": "FORBIDDEN",
    "表现为": "MANIFESTS_AS",
    "采用": "ADOPTED",
    "位于": "LOCATED_AT",
    "拆分为": "SPLIT_INTO",
    "要求": "REQUIRES",
    "与会": "ATTENDS",
    "排查": "TROUBLESHOOT_ORDER",
}
CLS_EN = {
    "人员": "Person",
    "组织": "Org",
    "产品": "Product",
    "技术": "Tech",
    "文档": "Doc",
    "参数值": "Value",
    "口径": "Caliber",
    "指标": "Metric",
    "流程": "Process",
    "事故": "Incident",
}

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


def en_for(kind: str, target: str, given: str, reg: dict, legacy: dict) -> tuple[str, str]:
    """按优先级取英文名，返回 (en, 来源)。

    1. 台账里有 → 用它（老类不改名，增量时图里的边不用重建）
    2. 提案给了合法英文名 → 用它并登记
    3. 旧表里有 → 用它并登记（v1 那 17 类的手工名字，别丢）
    4. 都没有 → 返回空，让调用方报错停下

    **不猜、不静默跳过**：静默跳过会让一个类凭空消失，比报错难查得多。
    """
    if target in reg[kind]:
        return reg[kind][target], "台账"
    g = (given or "").strip()
    if g and re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", g):
        reg[kind][target] = g
        return g, "提案"
    if target in legacy:
        reg[kind][target] = legacy[target]
        return legacy[target], "旧表"
    return "", ""


def main() -> int:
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
        en, how = en_for("rel", t, g.get("en"), reg, REL_EN)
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
        en, how = en_for("entity", g["target"], g.get("en"), reg, CLS_EN)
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
            "chunk_id": r["chunk_id"],
            "docId": r["docId"],
            "head": r["head"],
            "head_cls": cls_map.get(r["head_type"], "未归类"),
            "rel": r["rel"],
            "rel_cls": rel_cls or "其他",
            "rel_en": rel_en.get(rel_cls, "OTHER"),
            "tail": r["tail"],
            "tail_cls": cls_map.get(r["tail_type"], "未归类"),
            "head_type_raw": r["head_type"],
            "tail_type_raw": r["tail_type"],
            "evidence": r["evidence"],
        })
        if cls_map.get(r["head_type"]) is None or cls_map.get(r["tail_type"]) is None:
            stat["cls_other"] += 1

    ontology = {
        "version": "v1",
        "created": datetime.now().strftime("%Y-%m-%d %H:%M"),
        "source": "merge_proposal.json（WorkBuddy 归并）+ 人工修正",
        "relations": classes,
        "classes": entities,
        "dropped_names": sorted(drop_rels),
        "dropped_rel_classes": sorted(DROP_REL_CLASSES),
        "unmerged_names": [u["name"] for u in prop.get("unmerged", [])],
        "changelog": CHANGELOG,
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
        print("  补法：在 merge_proposal 里给这些类填 en，或在 data/v3/en_registry.json 里补一条。")
        print("  （en 一旦定下就别改，改了等于把图上已有的边换个名字。）")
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
