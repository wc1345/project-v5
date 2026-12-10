"""P4 本体归纳：把抽取出来的标签收拢成类。

这一步是老师那条线里最要紧的：本体不是事先定好的格子，是抽完收拢出来的产物。
所以输入只有 triples_raw.jsonl，不给它任何「应该有哪些类」的提示。

模型负责分组和写定义，代码负责核：
- 每个原始关系名必须且只能落在一类里（漏一个、重一个都报错，不让它蒙混）
- 每类必须有 definition 和 counterexample（没有反例的类等于没定边界）
- en 由模型给，apply_ontology 不再依赖写死的对照表——换领域不用改代码

用法：
    python src_v3/induce_ontology.py                 # 出 merge_proposal.json
    python src_v3/induce_ontology.py --check         # 只校验现有的提案
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(r"E:\项目\1")
RAW = ROOT / "data" / "v3" / "triples_raw.jsonl"
OUT = ROOT / "data" / "v3" / "merge_proposal.json"
ONT = ROOT / "data" / "v3" / "ontology.json"


def load_prior() -> dict:
    """把现在生效的本体整理成给模型看的「已有类」，同时给代码一份 name→en。

    为什么要有：12-09 16:25 那次模型是从零归的，把「载于」立成新类——它不知道
    已经有「记载」了，两边 en 都填 RECORDED_IN，自己都承认是一回事。
    不给它旧的，每批新文档都会重新发明一遍本体：今天「记载」、明天「载于」、
    后天「记在」，图上的类型名越积越多，还都是同义词。

    给的不是「应该有哪些类」的答案，是「已经有哪些类」的事实——增量得接着旧的走。
    """
    empty = {"rel_text": "", "ent_text": "", "rel": {}, "ent": {}}
    if not ONT.exists():
        return empty
    o = json.loads(ONT.read_text(encoding="utf-8"))
    rels = [c for c in (o.get("relations") or []) if c.get("status") == "active"]
    ents = [c for c in (o.get("classes") or []) if c.get("status") == "active"]
    return {
        "rel_text": "\n".join(
            f"- {c['name']} | {c['en']} | {c.get('definition', '')} | 反例：{c.get('counterexample', '')}"
            f" | 现有成员：{'、'.join((c.get('members') or [])[:8])}" for c in rels),
        "ent_text": "\n".join(
            f"- {c['name']} | {c['en']} | {c.get('definition', '')}"
            f" | 现有成员：{'、'.join((c.get('members') or [])[:8])}" for c in ents),
        "rel": {c["name"]: c["en"] for c in rels},
        "ent": {c["name"]: c["en"] for c in ents},
    }

REL_SYS = """你在给一家公司的知识图谱做本体归纳。

下面是从文档里自由抽取出来的**关系名**，不是任何人规定的，是抽取模型自己写的，
所以会又碎又乱、同一个意思有好几种写法。你要把它们收拢成 10–20 个**关系类**。

规矩：
1. `members` 要把给到的关系名**一个不落地交代掉**：要么归进某一类，要么放进 `unmerged`
   并写清为什么不归。同一个关系名只能出现在一处。
   **members 里每一项必须是上面清单里的原字符串，一个字都不许改**——包括虚词、空格、
   「含形态」「禁当」这种你看着别扭的写法，也照原样抄。清单里没有的名字不许自己造。
   （这一段是硬要求：造出来的名字对不回原文，整份提案就作废。）
2. `target` 是这一类的**干净名字**，2–4 个汉字；原始标签碎，不用跟它一样（比如成员「岗位名」归成类「岗位」）。
3. `en` 是这类的英文名，大写蛇形，例如 RESPONSIBLE、RECORDED_IN。
4. `definition` 一句话说清「什么连到什么」，别用「用于表示……关系」这种空话。
5. `counterexample` 必须写一个**具体的不算例**，说清边界在哪。写不出反例的类先别立。
6. **升格门槛**：出现少于 3 次的关系名不许硬合——它能塞进哪个类，只说明那个类松到什么都装得下。
   放进 `unmerged`，why 写「出现 N 次，不够升格」。
7. **只合并谓词本身是同一件事的**。「写成」「定位为」「简称叫」看着都像「是」，但不是一回事。
   归错会把历史边的语义改掉，比不归严重得多。
8. **如果下面给了「已有关系类」，先在已有类里认领。** 待归的关系名语义落进某个已有类的
   定义范围，就沿用它的 `target` 和 `en`，一个字都别改，**不要新建一个意思一样的类**。
   只有真的没有能装它的类，才立新类、给新的 en。
   这是增量：图里已经有这些类了，换名字等于把已有的边拆成两半。

只回 JSON，不要解释：
{"rel": [{"target": "...", "en": "UPPER_SNAKE", "definition": "...", "counterexample": "...",
          "members": ["原关系名1", "原关系名2"]}],
 "unmerged": [{"name": "原关系名", "why": "为什么不归"}]}
"""

ENT_SYS = """你在给一家公司的知识图谱做本体归纳。

下面是从文档里自由抽取出来的**实体类型标签**，也是抽取模型自己写的。
你要把它们收拢成 8–14 个**实体类**。

规矩：
1. `members` 必须把给到的标签**一个不落地**收进去，写原本的字。
2. `target` 2–4 个汉字的**干净类名**，不必等于某个原始标签（成员「人员名」归成类「人员」）。
3. `en` 英文名，首字母大写，例如 Person、Org、Product。
4. `definition` 一句话说清这个类装什么；`counterexample` 写一个具体的「不算」。
5. `side` 填 both / head / tail：这一类通常出现在关系头的写 head，通常做尾的写 tail，都有的写 both。
6. **如果下面给了「已有实体类」，先在已有类里认领。** 能装进已有类的就沿用它的
   `target` 和 `en`，不要另立一个意思一样的；真的装不进才新建。

只回 JSON：
{"entity_type": [{"target": "...", "en": "PascalCase", "definition": "...",
                  "counterexample": "...", "side": "both", "members": ["标签1"]}]}
"""


def collect() -> tuple[list[dict], list[dict]]:
    """按出现次数排好，每个标签带一句样例——不给样例，模型只能凭名字猜。"""
    rows = [json.loads(l) for l in RAW.read_text(encoding="utf-8").splitlines() if l.strip()]
    rel_cnt: Counter = Counter(r["rel"] for r in rows)
    rel_samp: dict[str, str] = {}
    for r in rows:
        rel_samp.setdefault(r["rel"], f"{r['head']} —{r['rel']}→ {r['tail']}")
    rels = [{"name": k, "count": v, "sample": rel_samp[k]} for k, v in rel_cnt.most_common()]

    ent_cnt: Counter = Counter()
    ent_samp: dict[str, str] = {}
    for r in rows:
        for side, name in (("head", r.get("head")), ("tail", r.get("tail"))):
            t = r.get(f"{side}_type")
            if not t:
                continue
            ent_cnt[t] += 1
            ent_samp.setdefault(t, f"{name}（{t}）")
    ents = [{"name": k, "count": v, "sample": ent_samp[k]} for k, v in ent_cnt.most_common()]
    return rels, ents


def snap_members(prop: dict, rel_names: set[str], ent_names: set[str]) -> list[str]:
    """把提案里被改写过的成员名，按最像的对回原始清单。

    为什么要这一步：模型归并时会把长关系名顺手缩短（「主持了周会」→「主持」），
    看着更整齐，但那名字在原文里不存在，校验一查整份提案就作废。
    12-10 第一次跑 V4 就是这样死的：55 个 members 全对不上。

    只在「像到 0.72 以上」才认，认不出的一律不动——宁可让它报错，
    也不许把两个本来不同的关系名硬捏成一个。
    """
    import difflib

    notes: list[str] = []
    for key, want in (("rel", rel_names), ("entity_type", ent_names)):
        pool = sorted(want)
        for g in prop.get(key) or []:
            ms: list[str] = []
            for m in g.get("members") or []:
                if m in want:
                    ms.append(m)
                    continue
                cand = difflib.get_close_matches(str(m), pool, n=1, cutoff=0.72)
                if cand:
                    ms.append(cand[0])
                    notes.append(f"{key} 类{g.get('target')!r}：{m!r} → {cand[0]!r}")
                else:
                    ms.append(m)      # 原样留着，交给校验
            g["members"] = ms
    for u in prop.get("unmerged") or []:
        nm = u.get("name")
        if nm and nm not in rel_names and nm not in ent_names:
            cand = difflib.get_close_matches(str(nm), sorted(rel_names | ent_names),
                                             n=1, cutoff=0.72)
            if cand:
                notes.append(f"候选池：{nm!r} → {cand[0]!r}")
                u["name"] = cand[0]
    return notes


def as_proposal(ont: dict) -> dict:
    """本体 → 提案格式。

    两套键名不一样：本体写 `name` / `relations` / `classes`，提案写
    `target` / `rel` / `entity_type`。12-10 零调用那次我把本体原样拷进提案文件，
    `apply` 读 `prop["rel"]` 读到空，20 个类当场归零——所有边都会变成 OTHER，
    而且不报错。拷之前必须转格式。
    """
    def grp(g: dict) -> dict:
        return {
            "target": g.get("name") or g.get("target") or "",
            "en": g.get("en") or "",
            "definition": g.get("definition") or "",
            "counterexample": g.get("counterexample") or "",
            "members": list(g.get("members") or []),
        }

    return {
        "rel": [grp(g) for g in ont.get("relations") or []],
        "entity_type": [grp(g) for g in ont.get("classes") or []],
        "unmerged": [{"name": n, "why": "上一轮判定不够升格，冻结沿用"}
                     for n in (ont.get("unmerged_names") or []) if isinstance(n, str) and n],
        "dropped_names": list(ont.get("dropped_names") or []),
    }


def frozen_names(ont: dict) -> set[str]:
    """已归过的名字：进了类的成员 + 候选池 + 判定删掉的。

    这些一律不再送模型。送进去它就有一百种理由重排，而重排一次图里的
    关系类型就换一套（12-10 实测：同一批数据两次归并，20 个类名换了 8 个）。
    """
    out: set[str] = set()
    for g in ont.get("relations") or []:
        out |= {m for m in (g.get("members") or []) if m}
    for g in ont.get("classes") or []:
        out |= {m for m in (g.get("members") or []) if m}
    out |= {n for n in (ont.get("unmerged_names") or []) if isinstance(n, str) and n}
    out |= {n for n in (ont.get("dropped_names") or []) if isinstance(n, str) and n}
    return out


def freeze_apply(prop: dict, ont: dict) -> list[str]:
    """把已生效的类钉回原样：名字、en、定义、反例照抄，成员只许加不许减。

    为什么不靠提示词：提示词说「已定的类一个字不许改」，模型的执行力度是
    「我尽量不改」。落盘这一步必须是硬的——老类名是图里关系和索引的一部分，
    改名等于把已有的边拆成两半，而且不会报错，只会多出一批孤儿边。
    """
    issues: list[str] = []
    for key, fkey in (("rel", "relations"), ("entity_type", "classes")):
        # 本体文件和提案的键名不一样：提案写 target，落地本体写 name。
        # 12-10 这里按 target 读本体，读到空字典，`if not old: continue` 一声不响跳过，
        # 打印还写着「一个没动 ✓」——校验了，只是校验了个寂寞。
        old: dict[str, dict] = {}
        for g in ont.get(fkey) or []:
            t = g.get("target") or g.get("name")
            if t:
                old[t] = g
        if not old:
            continue
        merged: list[dict] = []
        seen: set[str] = set()
        for g in prop.get(key) or []:
            t = g.get("target") or g.get("name")
            if t not in old:
                merged.append(g)          # 新立的类，放行
                continue
            base = old[t]
            was = set(base.get("members") or [])
            now = set(g.get("members") or [])
            lost = was - now
            if lost:
                issues.append(f"{key} 类 {t!r} 被删了成员 {sorted(lost)}")
                now |= was
            added = now - was
            if added:
                issues.append(f"{key} 类 {t!r} 收进新成员 {sorted(added)}")
            # 一律按提案格式写回去，en/定义/反例用冻结版
            merged.append({
                "target": t,
                "en": base.get("en") or "",
                "definition": base.get("definition") or "",
                "counterexample": base.get("counterexample") or "",
                "members": sorted(was | added),
            })
            seen.add(t)
        for t, base in old.items():
            if t not in seen:
                issues.append(f"{key} 类 {t!r} 模型没返回（已补回）")
                merged.append({
                    "target": t,
                    "en": base.get("en") or "",
                    "definition": base.get("definition") or "",
                    "counterexample": base.get("counterexample") or "",
                    "members": sorted(base.get("members") or []),
                })
        prop[key] = merged

    # 候选池和已删名单也要接回来：冻结时模型只看得到新名字，它给的 unmerged
    # 里不会有上一轮那 126 个，直接落盘等于把候选池清空——下一轮这些名字
    # 会被当成没归过重新送进去，等于又开了个后门让本体漂。
    old_un = [n for n in (ont.get("unmerged_names") or []) if isinstance(n, str) and n]
    cur_un = {u.get("name") for u in (prop.get("unmerged") or []) if u.get("name")}
    for n in old_un:
        if n not in cur_un:
            prop.setdefault("unmerged", []).append(
                {"name": n, "why": "上一轮判定不够升格，冻结沿用"})
    old_drop = [n for n in (ont.get("dropped_names") or []) if isinstance(n, str) and n]
    if old_drop:
        prop["dropped_names"] = sorted(set(prop.get("dropped_names") or []) | set(old_drop))
    return issues


def verify(prop: dict, rels: list[dict], ents: list[dict]) -> list[str]:
    """代码这边的硬检查。

    允许「拿不准的不合」——底稿的规矩是进候选池而不是硬合，所以 unmerged 里的
    标签算已交代。但不许漏、不许一个名字归两类、不许把原文的字改写了。
    `en` 可以不给（apply_ontology 有回落），给了就必须是干净的英文名。
    """
    bad: list[str] = []
    pool = {u.get("name") for u in (prop.get("unmerged") or []) if u.get("name")}
    for u in prop.get("unmerged") or []:
        if not u.get("why"):
            bad.append(f"候选池里的 {u.get('name')!r} 没写为什么不归")

    def check(groups, want: set[str], kind: str, need_en: bool):
        got: list[str] = []
        for g in groups:
            t = g.get("target")
            for f in ("target", "definition", "counterexample"):
                if not g.get(f):
                    bad.append(f"{kind} {t!r} 缺 {f}")
            if need_en:
                # 必须给 en，不是「给了就查格式」。图里的关系类型名靠它，
                # 增量时新类不断进来，没 en 就等于新东西进不了图。
                en = (g.get("en") or "").strip()
                if not en:
                    bad.append(f"{kind} {t!r} 缺 en（图里的类型名要用它，不能靠代码里那张旧表）")
                elif not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", en):
                    bad.append(f"{kind} {t!r} 的 en 不像英文名：{en!r}")
            members = list(g.get("members") or [])
            if not members:
                bad.append(f"{kind} {t!r} 没有 members")
            got += members
        # 类名是干净的类名，不必是某个原始标签——原始标签本来就碎
        dup = [k for k, v in Counter(got).items() if v > 1]
        if dup:
            bad.append(f"{kind}成员重复归类：{dup}")
        miss = sorted(want - set(got) - pool)
        if miss:
            bad.append(f"这些没归类也没进候选池：{miss}")
        # 只查 members 有没有改写原文；候选池两类共用，混着查会误报
        extra = sorted(set(got) - want)
        if extra:
            bad.append(f"这些 members 原文里没有（模型改写了）：{extra}")

    check(prop.get("rel") or [], {r["name"] for r in rels}, "关系类", need_en=True)
    # 实体类也要求 en：增量时新实体类型会不断进来，英文类型名靠提案给，
    # 不能再靠 apply_ontology 里那张写死的表（12-09 16:32 就是被它打死的）。
    check(prop.get("entity_type") or [], {e["name"] for e in ents}, "实体类", need_en=True)
    return bad


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true", help="只校验已有提案")
    ap.add_argument("--out", default="", help="写到别处（试跑用，不覆盖生效提案）")
    ap.add_argument("--in", dest="inp", default="",
                    help="输入的三元组（默认 V3 的；V4 传 data/v4/triples_all.jsonl）")
    ap.add_argument("--ont", default="",
                    help="拿哪份本体当旧本体参考（默认 V3 的；V4 第一次也读它，能沿用就沿用）")
    ap.add_argument("--freeze", default="",
                    help="冻结本体：给了它，只归没归过的名字，已生效的类一个字不动"
                         "（增量归并就该用这个，全量重归每次结论都不一样）")
    args = ap.parse_args()

    # collect()/load_prior() 读的是模块级 RAW/ONT，得改全局才生效
    global RAW, ONT
    if args.inp:
        RAW = Path(args.inp)
    if args.ont:
        ONT = Path(args.ont)
    if args.freeze and not args.ont:
        ONT = Path(args.freeze)      # 冻结的那份同时就是「旧本体」参考
    if not RAW.exists():
        print(f"输入不存在：{RAW}")
        return 2

    out = Path(args.out) if args.out else OUT

    rels, ents = collect()
    # 全量留一份：冻结时送给模型的只有新名字，但校验要对着全部名字查，
    # 不然后面的老类成员（那 56 个）会被判成「原文里没有」。
    orig_rels, orig_ents = list(rels), list(ents)
    prior = load_prior()
    print(f"原始关系名 {len(rels)} 个｜实体标签 {len(ents)} 个｜"
          + (f"带旧本体 {len(prior['rel'])} 关系类 / {len(prior['ent'])} 实体类（能沿用的沿用）"
             if prior["rel"] else "没有旧本体，从零归"))

    # 冻结：只留没归过的名字。已归过的不送模型，它就没机会重排。
    frozen: dict | None = None
    if args.freeze:
        fp = Path(args.freeze)
        if not fp.exists():
            print(f"冻结本体不存在：{fp}")
            return 2
        frozen = json.loads(fp.read_text(encoding="utf-8"))
        known = frozen_names(frozen)
        r0, e0 = len(rels), len(ents)
        rels = [r for r in rels if r["name"] not in known]
        ents = [e for e in ents if e["name"] not in known]
        print(f"冻结：已归过 {len(known)} 个名字 → 待归关系名 {len(rels)}（原 {r0}）"
              f"｜待归实体标签 {len(ents)}（原 {e0}）")
        if not rels and not ents:
            # 没有新名字 = 本体不该变。一份模型都不调，直接把冻结那份交出去，
            # 保证下游拿到的还是同一套类名。
            if out.resolve() == fp.resolve():
                print("没有新名字 → 本体一字不改（就地保留）")
            elif out.exists():
                # 提案已经在了就别重写：候选池那 126 条各自的「为什么不归」
                # 会被统一换成套话，事后没人看得出当初怎么判的。
                print(f"没有新名字 → 本体一字不改，没调模型（{out.name} 原样保留）")
            else:
                out.write_text(json.dumps(as_proposal(frozen), ensure_ascii=False, indent=2),
                               encoding="utf-8")
                print(f"没有新名字 → 本体一字不改，没调模型 -> {out.name}（转成提案格式）")
            return 0

    if args.check:
        prop = json.loads(out.read_text(encoding="utf-8"))
    else:
        sys.path.insert(0, str(ROOT / "src_v3"))
        from llm import chat_json

        rel_payload = "\n".join(f"- {r['name']}（{r['count']} 次）例：{r['sample']}" for r in rels)
        rel_user = f"关系名共 {len(rels)} 个：\n{rel_payload}"
        if prior["rel_text"]:
            rel_user = ("**这个图现在已经有下面这些关系类。增量：语义落在这里面的，"
                        "target 和 en 照抄，不要新建一个意思一样的。**\n"
                        f"{prior['rel_text']}\n\n{rel_user}")
        prop = chat_json([
            {"role": "system", "content": REL_SYS},
            {"role": "user", "content": rel_user},
        ], max_tokens=12000)

        ent_payload = "\n".join(f"- {e['name']}（{e['count']} 次）例：{e['sample']}" for e in ents)
        ent_user = f"实体类型标签共 {len(ents)} 个：\n{ent_payload}"
        if prior["ent_text"]:
            ent_user = ("**这个图现在已经有下面这些实体类。能装进已有类的照抄 target 和 en，"
                        "装不进的才新建。**\n"
                        f"{prior['ent_text']}\n\n{ent_user}")
        got_e = chat_json([
            {"role": "system", "content": ENT_SYS},
            {"role": "user", "content": ent_user},
        ], max_tokens=8000)
        prop["entity_type"] = got_e.get("entity_type") or []

    # 模型爱把「主持了周会」简化成「主持」——名字一改就对不回原文，整份提案会被判死。
    # 落盘前先在给定清单里找最像的那个；改了什么全部打出来，不悄悄改。
    # 真找不到最像的还是原样留着，让校验去报——不替模型圆。
    if not args.check:
        fixed = snap_members(prop, {r["name"] for r in orig_rels}, {e["name"] for e in orig_ents})
        if fixed:
            print(f"\n成员名回填 {len(fixed)} 处（模型改写了，按最像的对回原文）：")
            for s in fixed[:12]:
                print(" ", s)
            if len(fixed) > 12:
                print(f"  …还有 {len(fixed) - 12} 处")

    # 冻结模式：把老类钉回去。提示词是软的，这一步是硬的。
    if frozen is not None and not args.check:
        issues = freeze_apply(prop, frozen)
        touched = [s for s in issues if "收进新成员" not in s]
        print(f"\n冻结校验：{len(issues)} 处动静（新成员收编另算）")
        for s in issues[:14]:
            print("  ·", s)
        if len(issues) > 14:
            print(f"  …还有 {len(issues) - 14} 处")
        if not touched:
            print("  老类的名字/en/定义/成员一个没动 ✓")
        got_r = [m for g in prop.get("rel") or [] for m in (g.get("members") or [])]
        got_e = [m for g in prop.get("entity_type") or [] for m in (g.get("members") or [])]
        print(f"  落盘前长这样：关系类 {len(prop.get('rel') or [])} 个/成员 {len(got_r)}"
              f"｜实体类 {len(prop.get('entity_type') or [])} 个/成员 {len(got_e)}"
              f"｜候选池 {len(prop.get('unmerged') or [])}")

    bad = verify(prop, orig_rels, orig_ents)
    if bad:
        print("校验没过：")
        for b in bad:
            print("  -", b)
        print("\n没写文件。让模型重来或人工改，别带着残缺的本体往下走。")
        return 1

    if not args.check:
        out.write_text(json.dumps(prop, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"关系类 {len(prop['rel'])}｜实体类 {len(prop['entity_type'])}｜校验过 -> {out.name}")
    if prior["rel"]:
        reused = [g["target"] for g in prop["rel"] if g["target"] in prior["rel"]]
        fresh = [g["target"] for g in prop["rel"] if g["target"] not in prior["rel"]]
        print(f"  沿用老类 {len(reused)} 个｜新立 {len(fresh)} 个：{fresh or '无'}")
        for g in prop["rel"]:
            en = g.get("en")
            if g["target"] not in prior["rel"] and en in prior["rel"].values():
                old = next(n for n, e in prior["rel"].items() if e == en)
                print(f"  ⚠ 新类 {g['target']!r} 的 en {en} 跟老类 {old!r} 撞了"
                      f" —— 多半是同一个类被拆成两个")
    un = prop.get("unmerged") or []
    print(f"没归进去的（留给下轮候选池）：{un or '无'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
