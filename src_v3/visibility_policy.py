"""可见性从哪来：规则算出来的，人只审例外。

问题：14 份能手标，1400 份不能。owner 是「谁写的」不是「谁能看」（12-08 晚核过），
所以不能靠 frontmatter 直接推。真实的做法是一条链，越往后越贵：

  ① 来源/命名继承  目录、文件名前缀能覆盖的，一条规则管一批          ← 覆盖最多
  ② 元数据          frontmatter 的 status/updated 只当收紧信号（草稿不进检索）
  ③ 模型预标        LLM 读正文给建议 + 置信度，只用于规则判不了的那几份
  ④ 人审            改过的写进 review.jsonl，优先级最高，记谁改的、为什么
  ⑤ 默认封闭        没命中规则、也没人审过 → []，新文档不进库
  ⑥ 抽样审计        从规则推出的里面随机抽几份给人核，算出准确率

产出三份：
  visibility_proposed.json    推出来的表（格式和 visibility.json 一样）
  visibility_provenance.json  每份的标签来自哪一层（维护用；没这个半年后没人敢动）
  visibility_review.jsonl     人审台账（只追加，不覆盖）

用法：
    python src_v3/visibility_policy.py              # 只跑规则，不调模型
    python src_v3/visibility_policy.py --llm        # 规则判不了的交给模型预标
    python src_v3/visibility_policy.py --llm --write  # 通过就写回 visibility.json
"""
from __future__ import annotations

import argparse
import json
import random
import sys
from pathlib import Path

ROOT = Path(r"E:\项目\1")
DOCS = ROOT / "data" / "company" / "docs"
CUR = ROOT / "data" / "company" / "visibility.json"
PROPOSED = ROOT / "data" / "company" / "visibility_proposed.json"
PROV = ROOT / "data" / "company" / "visibility_provenance.json"
REVIEW = ROOT / "data" / "company" / "visibility_review.jsonl"

ALL_ROLES = ["exec", "dept:推理内核", "dept:算法", "dept:SRE", "dept:客户成功"]

# ① 来源/命名继承。一条规则管一批，reason 写给人看——被问「这标怎么来的」要答得出。
RULES = [
    {"id": "R1-对外材料", "pat": r"^(01|02|03|04|10|11|12|13)-", "tags": ["all"],
     "why": "公司介绍 / 员工手册 / 产品说明 / 招聘 JD / 技术博客 / 客户案例，本来就是对所有人说的"},
    {"id": "R2-部署SOP", "pat": r"^05-", "tags": ["exec", "dept:SRE", "dept:推理内核"],
     "why": "服务端部署操作，干这活的是 SRE 和推理内核组"},
    {"id": "R3-接入指南", "pat": r"^06-", "tags": ["exec", "dept:客户成功", "dept:算法"],
     "why": "客户接入手册，客户成功要拿去交付，算法要配合排查"},
    {"id": "R4-事故复盘", "pat": r"^0[78]-", "tags": ["exec", "dept:SRE"],
     "why": "事故复盘：exec 和 SRE 必看（事故归 SRE）；涉事部门正文里不一定写，要模型补、人审定",
     "extend_model": True},
    {"id": "R5-周会纪要", "pat": r"^09-", "tags": ["exec"],
     "why": "周会纪要是管理层口径，一线不需要；里面点名的分工不该扩散"},
    {"id": "R6-销售FAQ", "pat": r"^14-", "tags": ["exec", "dept:客户成功"],
     "why": "对客话术，只有客户成功拿去讲；工程侧照它答会答错口径"},
    {"id": "R7-底稿", "pat": r"^底稿", "tags": [],
     "why": "工厂真值，谁都不给，连 agent 都不该碰"},
]

# ④ 人审台账：{doc: {tags: [...], by: 谁, why: 为什么改}}
def load_review() -> dict[str, dict]:
    out: dict[str, dict] = {}
    if not REVIEW.exists():
        return out
    for line in REVIEW.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        try:
            r = json.loads(line)
        except json.JSONDecodeError:
            continue
        if r.get("doc") and "tags" in r:
            out[r["doc"]] = r          # 后来的覆盖先前的
    return out


def frontmatter(path: Path) -> dict:
    """只认文件头那几行，不引 yaml 依赖。"""
    fm: dict[str, str] = {}
    lines = path.read_text(encoding="utf-8").splitlines()
    if not lines or lines[0].strip() != "---":
        return fm
    for line in lines[1:]:
        if line.strip() == "---":
            break
        if ":" in line:
            k, v = line.split(":", 1)
            fm[k.strip()] = v.strip()
    return fm


def rule_for(doc: str) -> dict | None:
    import re
    for r in RULES:
        if re.match(r["pat"], doc):
            return r
    return None


# ③ 模型预标：只给规则判不了的那几份，且只能从 ALL_ROLES 里选
LLM_TAGS = """你是公司文档的权限管理员。只根据下面这份文档的内容，判断它应该给哪些人看。

可选标签（只能从中选，不许自创）：
- exec               高管层（CEO 及直属）
- dept:推理内核       推理内核组
- dept:算法          算法组
- dept:SRE           SRE 运维组
- dept:客户成功      客户成功（直接对客户说话的）
- all                全员可见

判断规则：
1. 含事故细节、客户名、薪酬、现金流、内部决策过程的，只给相关部门 + exec。
2. 已经对外发过的东西（公司介绍、产品说明、博客、招聘、案例）给 all。
3. 拿不准就往窄里给——给宽了是泄露，给窄了只是有人看不到，可以事后放开。
4. 不许因为「作者是谁」推断受众。

只回 JSON，不要解释：
{"tags": ["exec", "dept:SRE"], "confidence": 0.0-1.0, "why": "一句话"}
"""


def llm_suggest(doc: str, text: str) -> dict:
    sys.path.insert(0, str(ROOT / "src_v3"))
    from llm import chat_json

    body = text[:2500]
    out = chat_json([
        {"role": "system", "content": LLM_TAGS},
        {"role": "user", "content": f"文件名：{doc}\n\n正文：\n{body}"},
    ], max_tokens=4000)
    tags = [t for t in (out.get("tags") or []) if t in ALL_ROLES or t == "all"]
    if not tags:
        tags = []                      # 模型没给合法标签 -> 落到默认封闭，宁可空
    return {"tags": tags, "confidence": float(out.get("confidence") or 0.0),
            "why": str(out.get("why") or "")[:120]}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--llm", action="store_true", help="规则判不了的交给模型预标")
    ap.add_argument("--write", action="store_true", help="通过就写回 visibility.json")
    ap.add_argument("--sample", type=int, default=3, help="抽样审计几份")
    args = ap.parse_args()

    docs = sorted(p.stem for p in DOCS.glob("*.md"))
    review = load_review()
    cur = json.loads(CUR.read_text(encoding="utf-8"))
    cur = {k: v for k, v in cur.items() if not k.startswith("_")}

    proposed: dict[str, list[str]] = {}
    prov: dict[str, dict] = {}
    need_model: list[str] = []
    extend: list[tuple[str, str]] = []

    for doc in docs:
        if doc in review:                                   # ④ 人审最高
            proposed[doc] = list(review[doc]["tags"])
            prov[doc] = {"source": "human", "by": review[doc].get("by", ""),
                         "why": review[doc].get("why", ""), "confidence": 1.0}
            continue
        r = rule_for(doc)                                   # ① 命名继承
        if r:
            proposed[doc] = list(r["tags"])
            prov[doc] = {"source": r["id"], "why": r["why"], "confidence": 1.0}
            if r.get("extend_model"):
                extend.append((doc, r["id"]))               # 规则给骨架，部门让模型补
            continue
        need_model.append(doc)                              # 规则判不了

    # 规则给了基线，模型只补它没给的那部分；补错了由人审覆盖
    for doc, rule_id in extend:
        text = (DOCS / f"{doc}.md").read_text(encoding="utf-8")
        base = proposed[doc]
        if not args.llm:
            prov[doc]["source"] = rule_id + "+待模型补部门"
            continue
        try:
            s = llm_suggest(doc, text)
        except Exception as e:
            print(f"[模型预标失败] {doc}: {type(e).__name__}: {e}")
            prov[doc]["source"] = rule_id + "+模型失败"
            continue
        add = [t for t in s["tags"] if t not in base]
        proposed[doc] = base + add
        prov[doc] = {"source": rule_id + "+model", "why": f"{prov[doc]['why']}；模型补 {add or '无'}：{s['why']}",
                     "confidence": s["confidence"]}

    if need_model and args.llm:
        for doc in need_model:
            text = (DOCS / f"{doc}.md").read_text(encoding="utf-8")
            try:
                s = llm_suggest(doc, text)
            except Exception as e:
                print(f"[模型预标失败] {doc}: {type(e).__name__}: {e}")
                proposed[doc], prov[doc] = [], {"source": "default-closed", "why": "模型没跑通，按默认封闭", "confidence": 0.0}
                continue
            proposed[doc] = s["tags"]
            prov[doc] = {"source": "model", "why": s["why"], "confidence": s["confidence"]}
    for doc in need_model:
        if doc not in proposed:                             # ⑤ 默认封闭
            proposed[doc] = []
            prov[doc] = {"source": "default-closed",
                         "why": "没有命名规则命中，也没人工审过；新文档没标就不入库", "confidence": 0.0}

    # ② 元数据只当收紧信号：草稿不进检索（这一条不新增可见性，只提醒）
    tighten = []
    for doc in docs:
        fm = frontmatter(DOCS / f"{doc}.md")
        if fm.get("status") in ("草稿", "已过期"):
            tighten.append((doc, fm.get("status")))

    # ---- 跟手标表对比：差在哪
    diff = [(d, sorted(cur.get(d, [])), sorted(proposed.get(d, [])))
            for d in sorted(set(cur) | set(proposed))
            if sorted(cur.get(d, [])) != sorted(proposed.get(d, []))]

    print(f"文档 {len(docs)} 份｜人审 {sum(1 for p in prov.values() if p['source'] == 'human')}"
          f"｜命名规则 {sum(1 for p in prov.values() if p['source'].startswith('R'))}"
          f"｜模型预标 {sum(1 for p in prov.values() if p['source'] == 'model')}"
          f"｜默认封闭 {sum(1 for p in prov.values() if p['source'] == 'default-closed')}")
    print("\n=== 跟手标表不一致的 ===")
    if not diff:
        print("（没有。规则把 14 份手标的结果全复现出来了）")
    for d, a, b in diff:
        print(f"  {d}\n    手标 {a}\n    推出 {b}  ← {prov.get(d, {}).get('source')}")

    print("\n=== 需要人来盯的 ===")
    if tighten:
        for d, st in tighten:
            print(f"  {d}：status={st}（草稿/过期的不进检索，或至少别当唯一依据）")
    low = [(d, p) for d, p in prov.items() if p["source"] == "model" and p["confidence"] < 0.7]
    for d, p in low:
        print(f"  {d}：模型置信 {p['confidence']:.2f}，按高风险交人审 —— {p['why']}")

    # ⑥ 抽样审计：从规则推出的里面抽，给人核，算出「规则准不准」
    auto = [d for d, p in prov.items() if p["source"].startswith("R")]
    if auto and args.sample:
        random.seed(0)                                       # 固定种子：同一批表反复跑抽同样几份
        pick = random.sample(auto, min(args.sample, len(auto)))
        print(f"\n=== 抽样审计（{len(pick)}/{len(auto)} 份，固定种子，可复现）===")
        for d in pick:
            print(f"  {d} -> {proposed[d]}\n    理由：{prov[d]['why']}")

    PROPOSED.write_text(json.dumps({"_note": "由 visibility_policy.py 推出，人审台账在 visibility_review.jsonl",
                                    **proposed}, ensure_ascii=False, indent=2), encoding="utf-8")
    PROV.write_text(json.dumps(prov, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n写出 {PROPOSED.name} / {PROV.name}")

    if args.write:
        if diff:
            print("\n有不一致，没写回。先看差异表：该改的是规则还是人的标注？")
            return 1
        CUR.write_text(json.dumps(cur | proposed, ensure_ascii=False, indent=2), encoding="utf-8")
        print("一致，已写回 visibility.json")
    return 0


if __name__ == "__main__":
    sys.exit(main())
