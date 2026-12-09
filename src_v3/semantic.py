"""V3 语义计算层（第二轮）：中文问句 -> 图上路径 + 原文证据。

只交路径和证据，不写自然语言答案。三段：link -> infer -> run。

第二轮修四处：
  ① 真最长匹配 + 泛词黑名单 STOPNAMES + 长度门槛（子串匹配不再把泛词当实体）
  ② OTHER 边一律不用（仅 --allow-other 调试时可放开）
  ③ 模板两端标签约束（不符合的路径丢掉）
  ④ what_is 先查 RECORDED_IN 给定义，查不到才退 SERVES

跑法（cwd = E:/项目/1）：
  E:/项目/.venv/Scripts/python.exe src_v3/semantic.py "陈屿负责什么"
  E:/项目/.venv/Scripts/python.exe src_v3/semantic.py --eval
  E:/项目/.venv/Scripts/python.exe src_v3/semantic.py --allow-other "恒远制造是哪家客户"  # 调试

只改本文件，不动其他文件。
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ROOT = Path(__file__).resolve().parent.parent          # E:\项目\1
ENV = ROOT.parent / ".env"                              # E:\项目\.env
ONT_PATH = ROOT / "data" / "v3" / "ontology.json"

ONT = json.loads(ONT_PATH.read_text(encoding="utf-8"))
ONTO_VERSION = ONT.get("version", "v1")
BASE_RELS = [r["en"] for r in ONT["relations"]]         # 白名单，天然不含 OTHER
REL_SET = set(BASE_RELS) | {"OTHER"}                    # 校验用：OTHER 是合法类型但默认禁用
LABELS = {"V3_" + c["en"] for c in ONT["classes"]} | {"V3_Other"}
PERSON_LABEL = "V3_Person"
INCIDENT_LABEL = "V3_Incident"

# ② OTHER 默认关闭；--allow-other 只给调试用
ALLOW_OTHER = False


def rel_names() -> list[str]:
    return BASE_RELS + (["OTHER"] if ALLOW_OTHER else [])


TEMPLATES = ["who_owns", "what_owns", "incident_of", "metric_of",
             "depends_on", "doc_of", "what_is"]

# ③ 模板约束：head/tail 是「主体端 -> 答案端」（query_edges 会把 subject 放 from、另一端放 to）。
#    None = 任意；关系全部来自本体白名单。
TEMPLATE_SPEC = {
    "who_owns":    {"rels": ["RESPONSIBLE"], "head": None,                     "tail": {PERSON_LABEL}},
    "what_owns":   {"rels": ["RESPONSIBLE"], "head": {PERSON_LABEL},           "tail": None},
    "incident_of": {"rels": ["OCCURRED_AT", "MANIFESTS_AS", "ATTRIBUTED_TO", "REMEDIED_BY"],
                    "head": {INCIDENT_LABEL}, "tail": None},
    "metric_of":   {"rels": ["MEASURES"], "head": None, "tail": {"V3_Value", "V3_Metric"}},
    "depends_on":  {"rels": ["REQUIRES"], "head": None, "tail": None},
    "doc_of":      {"rels": ["RECORDED_IN"], "head": None, "tail": {"V3_Doc"}},
    # ④ what_is 分阶段：RECORDED_IN 优先（定义），查不到退 SERVES（行业/场景）
    "what_is":     {"rels": ["RECORDED_IN", "SERVES"], "head": None,
                    "tail": {"V3_Doc", "V3_Product"}, "staged": True},
}

# ① 泛词黑名单：命中就跳过，不进 matched。不许删，可往上加。
STOPNAMES = set("""
文档 客户 部门 产品 公司 团队 时间 参数 指标 流程 系统 配置 服务 平台
测试 上线 报错 环境 版本 数据 token 制造 金融 项目 需求 人员 组织 口径
单位 会议 检查 步骤 状态 单据 申请 审批
""".split())

# 规则表，顺序即优先级（与说明中的表一致）
RULES = [
    (["谁负责", "谁管", "谁带", "负责人"], "who_owns"),
    (["负责什么", "哪个部门"], "what_owns"),
    (["出过什么", "事故", "为什么出", "怎么挂的"], "incident_of"),
    (["多少", "几", "阈值", "上限", "SLA", "指标"], "metric_of"),
    (["依赖", "需要", "要求", "前置", "必须先"], "depends_on"),
    (["写在", "在哪份", "哪份文档", "出处"], "doc_of"),
    (["是什么", "介绍", "干什么的"], "what_is"),
]
QWORDS = [w for words, _ in RULES for w in words] + ["哪家客户", "哪家", "哪个", "哪条", "什么"]

DRV = None
_NODE_TABLE = None


def load_env() -> dict:
    env = {}
    if ENV.exists():
        for line in ENV.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                env[k.strip()] = v.strip()
    return env


def driver():
    global DRV
    if DRV is None:
        from neo4j import GraphDatabase
        env = load_env()
        DRV = GraphDatabase.driver(
            env.get("NEO4J_URI", "bolt://localhost:7687"),
            auth=(env.get("NEO4J_USER", "neo4j"), env.get("NEO4J_PASS", "")),
        )
    return DRV


# ---------------------------------------------------------------- ① 实体链接
def node_table() -> list[tuple[str, str]]:
    """启动时把图上所有 (name, label) 拉下来，按名字长度降序。"""
    global _NODE_TABLE
    if _NODE_TABLE is None:
        rows = driver().session().run(
            "MATCH (n) WHERE any(l IN labels(n) WHERE l STARTS WITH 'V3_') "
            "RETURN n.name AS name, labels(n) AS ls"
        ).data()
        tab = []
        for r in rows:
            labs = [l for l in (r["ls"] or []) if l in LABELS]
            if r["name"] and labs:
                tab.append((r["name"], labs[0]))
        tab.sort(key=lambda x: -len(x[0]))          # 长名优先
        _NODE_TABLE = tab
    return _NODE_TABLE


def names_in(text: str, how: str) -> list[dict]:
    """① 真最长匹配：候选按长度降序，逐个在 text 里找位置；
    位置已被更长命中占住的短名跳过。黑名单与单字名不参与。"""
    occupied: list[tuple[int, int]] = []
    out: list[dict] = []
    for name, label in node_table():
        if len(name) < 2 or name in STOPNAMES:      # 长度门槛 + 黑名单
            continue
        start = text.find(name)
        if start < 0:
            continue
        end = start + len(name)
        if any(not (end <= s or start >= e) for s, e in occupied):
            continue                                # 与更长命中重叠 -> 跳过
        occupied.append((start, end))
        out.append({"name": name, "label": label, "how": how})
    return out


def unmatched_parts(text: str, matched: list[dict]) -> list[str]:
    rest = text
    for m in sorted(matched, key=lambda x: -len(x["name"])):
        rest = rest.replace(m["name"], " ")
    for w in sorted(QWORDS, key=len, reverse=True):
        rest = rest.replace(w, " ")
    toks = re.findall(r"[\u4e00-\u9fff]{2,8}|[A-Za-z][A-Za-z0-9_-]{1,}", rest)
    seen = {m["name"] for m in matched}
    return [t for t in toks if t not in seen]


def link(text: str) -> dict:
    """只做精确最长匹配。命中为空就是「图里没有这个」——
    不再用向量兜底往 matched 里塞泛词/邻近实体（那会破坏「空」这一正确答案）。"""
    matched = names_in(text, "exact")
    return {"matched": matched, "unmatched": unmatched_parts(text, matched)}


# ---------------------------------------------------------------- ② 意图 -> 模板
def pick_subject(matched: list[dict], kind: str = "longest") -> str:
    if not matched:
        return ""
    if kind == "person":
        for m in matched:
            if m["label"] == PERSON_LABEL:
                return m["name"]
    if kind == "nonperson":
        cand = [m for m in matched if m["label"] != PERSON_LABEL]
        if cand:
            return max(cand, key=lambda m: len(m["name"]))["name"]
    if kind == "incident":
        for m in matched:
            if m["label"] == INCIDENT_LABEL:
                return m["name"]
    return max(matched, key=lambda m: len(m["name"]))["name"]


def rule_infer(text: str, matched: list[dict]) -> dict | None:
    for words, tpl in RULES:
        if any(w in text for w in words):
            if tpl == "who_owns":
                subj = pick_subject(matched, "nonperson")
            elif tpl == "what_owns":
                subj = pick_subject(matched, "person")
            elif tpl == "incident_of":
                subj = pick_subject(matched, "incident")
            else:
                subj = pick_subject(matched)
            args = {"subject": subj}
            if tpl == "metric_of":
                args["qualifier"] = next((w for w in ["SLA", "阈值", "上限", "指标", "多少", "几"]
                                          if w in text), "")
            return {"template": tpl, "args": args, "how": "rule"}
    return None


def llm_infer(text: str, matched: list[dict]) -> dict:
    """只在规则判不出时调；模型只准选模板 + 从 matched 里挑主体。"""
    import llm as _llm                    # 一个口：LLM_* 优先，老 DEEPSEEK_* 兜底
    base, key, model = _llm.credentials()
    names = [m["name"] for m in matched]
    rel_defs = "\n".join(
        f"- {r['name']}（{r['en']}）：{r['definition']} 反例：{r['counterexample']}"
        for r in ONT["relations"]
    )
    system = (
        "你是语义层的意图分类器。只输出一个 JSON，不要解释：\n"
        '{"template": "...", "args": {"subject": "..."}}\n'
        f"template 只能是这七个之一：{', '.join(TEMPLATES)}；给不出就填 other。\n"
        f"subject 必须原样取自这个列表（不许自己编实体名）：{json.dumps(names, ensure_ascii=False)}\n"
        f"可选关系定义供判断：\n{rel_defs}"
    )
    result = {"template": "other", "args": {"subject": names[0] if names else ""}, "how": "llm"}
    if not key:
        print("[warn] 没有 LLM_API_KEY / DEEPSEEK_API_KEY，模型兜底不可用", file=sys.stderr)
        return result
    try:
        import requests
        r = requests.post(
            base.rstrip("/") + "/chat/completions",
            headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
            json={"model": model, "temperature": 0,
                  "response_format": {"type": "json_object"},
                  "messages": [{"role": "system", "content": system},
                               {"role": "user", "content": text}]},
            timeout=90,
        )
        r.raise_for_status()
        content = r.json()["choices"][0]["message"]["content"] or ""
        content = re.sub(r"<think[\s\S]*?<｜end▁of▁thinking｜>", "", content).strip()
        content = re.sub(r"^```(?:json)?|```$", "", content, flags=re.M).strip()
        data = json.loads(content) if content else {}
        tpl = data.get("template")
        if tpl in TEMPLATES:
            result["template"] = tpl
        subj = (data.get("args") or {}).get("subject")
        if subj in names:
            result["args"]["subject"] = subj
    except Exception as exc:
        print(f"[warn] 模型兜底失败: {type(exc).__name__}: {exc}", file=sys.stderr)
    return result


def infer(text: str, matched: list[dict]) -> dict:
    rule = rule_infer(text, matched)
    has_q = any(w in text for w in QWORDS)
    if rule and matched:
        return rule
    if has_q or matched:
        return llm_infer(text, matched)
    return {"template": "other", "args": {"subject": pick_subject(matched)}, "how": "rule"}


# ---------------------------------------------------------------- ③ 执行与约束
def _first_v3(labels: list[str] | None) -> str:
    for l in (labels or []):
        if l in LABELS:
            return l
    return ""


def query_edges(name: str, rels: list[str], qualifier: str = "",
                head: set | None = None, tail: set | None = None,
                visible: set[str] | None = None) -> list[dict]:
    """查一跳边；② rels 来自白名单（默认无 OTHER）；
    ③ 按 head/tail 标签约束过滤；输出时把 subject 放 from、答案端放 to。
    ⑤ 给了 `visible` 就把可见性压进 Cypher：越域边不进结果集，不是算完再丢。
       给空集合 = 默认封闭（一条都查不到），这是有意的。"""
    if not name or not rels:
        return []
    bad = [r for r in rels if r not in REL_SET]
    if bad:
        raise ValueError(f"非法关系类型: {bad}")
    if "OTHER" in rels and not ALLOW_OTHER:
        rels = [r for r in rels if r != "OTHER"]       # ② 默认绝不查 OTHER
    if not rels:
        return []
    rel_token = "|".join(rels)          # 只由本体白名单拼成，不含用户输入
    cypher = (
        f"MATCH (a)-[r:{rel_token}]->(b) "
        f"WHERE r.ontology=$v AND (a.name=$n OR b.name=$n) "
        "AND r.evidence IS NOT NULL AND r.evidence<>'' "
    )
    params: dict = {"v": ONTO_VERSION, "n": name}
    if visible is not None:
        # ⑤ 藏在 WHERE 里：越域的边连候选都算不上，不会挤掉可见的边，也不会
        #    让「有这么一条路」这件事从条数、顺序里漏出去。
        cypher += "AND r.doc_id IN $docs "
        params["docs"] = sorted(visible)
    cypher += (
        "RETURN a.name AS f, labels(a) AS la, type(r) AS rel, b.name AS t, labels(b) AS lb, "
        "       r.evidence AS ev, r.doc_id AS doc, r.chunk_id AS cid "
        "LIMIT 50"
    )
    rows = driver().session().run(cypher, **params).data()
    paths, seen = [], set()
    for x in rows:
        ev = x["ev"] or ""
        if qualifier and qualifier not in ev and qualifier not in (x["f"] or "") \
                and qualifier not in (x["t"] or ""):
            continue
        fl, tl = _first_v3(x["la"]), _first_v3(x["lb"])
        if x["f"] == name:
            from_n, from_l, to_n, to_l = x["f"], fl, x["t"], tl
        else:
            from_n, from_l, to_n, to_l = x["t"], tl, x["f"], fl
        # ③ 两端标签约束（作用重排后的主体端/答案端）
        if head is not None and from_l not in head:
            continue
        if tail is not None and to_l not in tail:
            continue
        key = (from_n, x["rel"], to_n)
        if key in seen:
            continue
        seen.add(key)
        paths.append({"from": from_n, "rel": x["rel"], "to": to_n,
                      "from_label": from_l, "to_label": to_l,
                      # from/to 是「主体端 → 答案端」，给上层组织语言用；真实方向另存一份。
                      # 只留主体优先的话，「KnowHub -SERVES-> 恒远制造」会被读成
                      # 「恒远制造 -SERVES-> KnowHub」，等于在答案里又造了一次方向错误。
                      "dir_head": x["f"], "dir_tail": x["t"],
                      "arrow": f"{x['f']} -{x['rel']}-> {x['t']}",
                      "flipped": x["f"] != name,
                      "evidence": ev, "doc_id": x["doc"] or "", "chunk_id": x["cid"] or ""})
    return paths


def query_by_template(subj: str, tpl: str, qualifier: str = "",
                      visible: set[str] | None = None) -> list[dict]:
    spec = TEMPLATE_SPEC.get(tpl)
    if not spec:
        return []
    if spec.get("staged"):
        # ④ what_is：RECORDED_IN 优先给定义；查不到才退 SERVES（此时不套 tail）
        p = query_edges(subj, ["RECORDED_IN"], qualifier, head=spec["head"], tail=spec["tail"],
                        visible=visible)
        if p:
            return p
        return query_edges(subj, ["SERVES"], qualifier, head=spec["head"], tail=None,
                           visible=visible)
    return query_edges(subj, spec["rels"], qualifier, head=spec["head"], tail=spec["tail"],
                       visible=visible)


def run(text: str, visible: set[str] | None = None) -> dict:
    """`visible` 传了就是「按这个可见域查」：越域边在 Cypher 里就不进结果。"""
    lk = link(text)
    matched = lk["matched"]
    base = {"question": text, "matched": matched}
    if not matched:                                    # ① 命中为空 -> 直接判「图里没有」
        return {**base, "ok": False, "template": "other", "how": "rule",
                "paths": [], "reason": "图里没有这个"}
    inf = infer(text, matched)
    tpl, args = inf["template"], inf["args"]
    subj = args.get("subject") or pick_subject(matched)
    paths = query_by_template(subj, tpl, args.get("qualifier", ""), visible=visible)
    relaxed = False
    if not paths:
        # 放宽：关系放开到全部（仍无 OTHER），不再套标签约束——只做一跳邻居兜底
        relaxed = True
        paths = query_edges(subj, rel_names(), visible=visible)
    if not paths:
        # ② 只有 OTHER 边、或压根没边 -> 算「没查到」
        return {**base, "ok": False, "template": tpl, "how": inf["how"],
                "paths": [], "reason": "图里没有这个"}
    return {**base, "ok": True, "template": tpl,
            "how": ("llm" if not relaxed and inf["how"] == "llm" else inf["how"]),
            "paths": paths, "reason": ""}


# ---------------------------------------------------------------- 自测
EVAL_QUESTIONS = [
    "陈屿负责什么",
    "推理内核谁负责",
    "11 月那次权限越界为什么出的事",
    "首 token 的 SLA 是多少",
    "KnowHub 是什么",
    "PD 分离写在哪份文档里",
    "缓存上限要求多少",
    "恒远制造是哪家客户",
    "郑野负责哪个部门",
    "公司有几条产品线",
]

# 期望表 = 说明原文编码成可核对的规格（不改期望、不写死答案）
EXPECTATIONS = {
    "陈屿负责什么":              {"mode": "tail_name",  "value": "产品", "desc": "有路径，尾是 V3_Product（产品）"},
    "推理内核谁负责":            {"mode": "tail_label", "value": PERSON_LABEL, "desc": "有路径，尾是 V3_Person（林恪 / 王砚）"},
    "11 月那次权限越界为什么出的事": {"mode": "has_rel_any", "value": ["OCCURRED_AT", "ATTRIBUTED_TO"], "desc": "有路径，含 OCCURRED_AT 或 ATTRIBUTED_TO"},
    "首 token 的 SLA 是多少":    {"mode": "empty",      "desc": "空（命中为空，或只连 OTHER）"},
    "KnowHub 是什么":           {"mode": "prefer_rel", "value": ["RECORDED_IN", "SERVES"], "desc": "有路径，优先 RECORDED_IN"},
    "PD 分离写在哪份文档里":      {"mode": "tail_label", "value": "V3_Doc", "desc": "有路径，尾是 V3_Doc"},
    "缓存上限要求多少":          {"mode": "empty",      "desc": "空（图上没有这个值）"},
    "恒远制造是哪家客户":        {"mode": "no_other",   "desc": "有路径，但 OTHER 边不许出现"},
    "郑野负责哪个部门":          {"mode": "tail_label", "value": "V3_Org", "desc": "有路径，尾是 V3_Org"},
    "公司有几条产品线":          {"mode": "empty",      "desc": "空"},
}


def judge(r: dict, exp: dict) -> bool:
    paths = r["paths"]
    mode = exp["mode"]
    if mode == "empty":
        return not r["ok"] and not paths
    if mode == "tail_name":
        return r["ok"] and any(p["to"] == exp["value"] for p in paths)
    if mode == "tail_label":
        return r["ok"] and any(p["to_label"] == exp["value"] for p in paths)
    if mode == "has_rel_any":
        return r["ok"] and any(p["rel"] in exp["value"] for p in paths)
    if mode == "no_other":
        return r["ok"] and paths and all(p["rel"] != "OTHER" for p in paths)
    if mode == "prefer_rel":
        if not (r["ok"] and paths):
            return False
        if any(p["rel"] == "OTHER" for p in paths):
            return False
        rels = [p["rel"] for p in paths]
        allowed = set(exp["value"])
        if not set(rels) <= allowed:
            return False
        # RECORDED_IN 若出现，必须排在 SERVES 之前
        if "RECORDED_IN" in rels and "SERVES" in rels:
            return rels.index("RECORDED_IN") < rels.index("SERVES")
        return True
    return False


def eval_main() -> int:
    print("问题 | 命中实体 | 模板 | 路径数 | 符合/不符合 | 期望")
    ok_cnt = 0
    for q in EVAL_QUESTIONS:
        r = run(q)
        ents = ",".join(m["name"] for m in r["matched"]) or "-"
        n = len(r["paths"])
        exp = EXPECTATIONS[q]
        ok = judge(r, exp)
        ok_cnt += int(ok)
        print(f"{q} | {ents} | {r['template']}({r['how']}) | {n} | "
              f"{'符合' if ok else '不符合'} | {exp['desc']}")
    print(f"{ok_cnt}/10 符合")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("question", nargs="*")
    ap.add_argument("--eval", action="store_true")
    ap.add_argument("--allow-other", action="store_true", help="调试用：允许 OTHER 边参与查询")
    args = ap.parse_args()
    global ALLOW_OTHER
    ALLOW_OTHER = args.allow_other
    if args.eval:
        return eval_main()
    q = " ".join(args.question).strip()
    if not q:
        ap.error("需要给一个问句，或用 --eval")
    print(json.dumps(run(q), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
