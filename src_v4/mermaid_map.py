# -*- coding: utf-8 -*-
"""V4 图文件（mermaid）→ 三元组。图不走切块，直接解析。

mermaid 里的 `CEO --> PROD` 本来就是一条边，`INF["推理内核｜林恪（CTO）"]`
本来就是一个节点。让模型去「抽取」它，等于把画好的关系重新猜一遍——
跟让人去抽花名册是同一个错。

V4 有两张图：
    组织架构_2026-12.mermaid   部门、负责人、下属职能单元  → 组织 + 人员
    架构图_v3.mermaid          产品架构的组件与流向        → 技术

节点标签是 `左｜右`，但方向不统一，得看值：
    PROD["产品｜顾岚"]          左=部门  右=人
    CEO["陈屿｜CEO（兼管产品）"]  左=人    右=职务
    I1["王砚 P7｜PD 分离与缓存"]  左=人+级别  右=职能

判断靠花名册：左边在花名册里 → 左边是人；不放心就查右边。

输出跟 mappers.py 同形状（evidence_kind="graph_node"），两条通道进同一个校验器。

    python src_v4/mermaid_map.py                    # 扫 data/v4/raw 里所有 .mermaid
    python src_v4/mermaid_map.py --out x.jsonl
    python src_v4/mermaid_map.py --show             # 只打印，看解析对不对
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys

sys.stdout.reconfigure(errors="replace")

ROOT = r"E:\项目\1"
RAW = os.path.join(ROOT, "data", "v4", "raw")
DEFAULT_OUT = os.path.join(ROOT, "data", "v4", "triples_graph.jsonl")

NODE_RE = re.compile(r'^\s*([A-Za-z0-9_]+)\s*\[\s*"([^"]*)"\s*\]')
# 边里内联定义节点：INF --> I1["王砚 P7｜PD 分离与缓存"]
# 不认这个写法，八个下级单元会整个漏掉（12-10 真漏过一次，别删）
EDGE_INLINE_RE = re.compile(
    r'^\s*([A-Za-z0-9_]+)\s*-{2,3}>\s*([A-Za-z0-9_]+)\s*\[\s*"([^"]*)"\s*\]')
EDGE_RE = re.compile(r"^\s*([A-Za-z0-9_]+)\s*-{2,3}>\s*([A-Za-z0-9_]+)\s*$")
LEVEL_RE = re.compile(r"\s*[PM]\d\s*$")
# 「CEO」「CTO（兼管产品）」这种只有职务的右半，说明节点本身是人，不是部门
ROLE_ONLY_RE = re.compile(r"^[A-Z]{2,5}(（.*）|\(.*\))?$")


def _open_text(path: str) -> str:
    raw = open(path, "rb").read()
    for enc in ("utf-8-sig", "utf-8", "gbk", "gb18030"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def load_people() -> set[str]:
    """花名册里的人名。查不到就返回空集——空集只会让判断更保守，不会乱认。"""
    import openpyxl
    people: set[str] = set()
    for dirpath, _d, files in os.walk(RAW):
        for n in files:
            if "花名册" in n and n.endswith(".xlsx"):
                try:
                    wb = openpyxl.load_workbook(os.path.join(dirpath, n),
                                                read_only=True, data_only=True)
                    it = wb.worksheets[0].iter_rows(values_only=True)
                    hdr = [str(h).strip() if h else "" for h in next(it)]
                    if "姓名" in hdr:
                        col = hdr.index("姓名")
                        for r in wb.worksheets[0].iter_rows(values_only=True):
                            if r and len(r) > col and r[col]:
                                people.add(str(r[col]).strip())
                except Exception:      # noqa: BLE001
                    pass
    return people


def split_label(label: str, people: set[str]) -> tuple[str, str, str]:
    """`左｜右` → (左, 右, 类型)。类型是 dept/person/unknown 里左边那个的身份。"""
    label = label.strip()
    if "｜" in label or "|" in label:
        left, right = re.split(r"[｜|]", label, maxsplit=1)
        left, right = left.strip(), right.strip()
    else:
        return label, "", "same"

    left_name = LEVEL_RE.sub("", left).strip()      # 「王砚 P7」→「王砚」
    right_name = re.sub(r"[（(].*?[）)]", "", right).strip()   # 「林恪（CTO）」→「林恪」
    if left_name in people:
        return left, right, "person"
    if right_name in people:
        return left, right, "dept"
    # 花名册里查不到：短的一边更像人名/职务，先当部门，标 unknown 让人看
    return left, right, "unknown"


def parse(path: str, people: set[str]) -> tuple[list[dict], list[str]]:
    txt = _open_text(path)
    name = os.path.basename(path)
    doc_id = f"x:{name}"
    # 组织架构图出组织/人员，其它图（产品架构）出技术件
    is_org = "组织" in name

    nodes: dict[str, dict] = {}
    edges: list[tuple[str, str]] = []
    for ln in txt.splitlines():
        m = EDGE_INLINE_RE.match(ln)
        if m:
            a, b, label = m.group(1), m.group(2), m.group(3)
            nodes.setdefault(b, {"label": label})
            edges.append((a, b))
            continue
        m = NODE_RE.match(ln)
        if m:
            key, label = m.group(1), m.group(2)
            if key not in nodes:
                nodes[key] = {"label": label}
            continue
        e = EDGE_RE.match(ln)
        if e:
            edges.append((e.group(1), e.group(2)))

    triples: list[dict] = []
    warns: list[str] = []
    cls_default = "组织" if is_org else "技术"

    def strip_role(s: str) -> str:
        return re.sub(r"[（(].*?[）)]", "", s).strip()

    def job_of(label: str) -> str:
        """标签里的职务，两种写法都认：

            林恪（CTO）              → CTO   职务写在括号里
            陈屿｜CEO（兼管产品）     → CEO   职务在右半、括号里是中文注解

        只认整段都是大写字母的那一节。中文（「兼管产品」）是注解，不是岗位名。
        """
        m = re.search(r"[（(]([^）)]*)[）)]", label)
        if m:
            for part in re.split(r"[，,、/]", m.group(1)):
                part = part.strip()
                if re.fullmatch(r"[A-Z]{2,6}", part):
                    return part
        if "｜" in label or "|" in label:
            right = re.split(r"[｜|]", label, maxsplit=1)[1].strip()
            head = re.sub(r"[（(].*?[）)]", "", right).strip()
            if re.fullmatch(r"[A-Z]{2,6}", head):
                return head
        return ""

    def node_entity(key: str) -> tuple[str, str, str]:
        """节点 → (类名, 主实体名, 负责人)。一个节点拆成「单元」和「人」两半。

            「产品｜顾岚」        单元=产品   人=顾岚
            「王砚 P7｜PD 分离与缓存」 单元=PD 分离与缓存  人=王砚
            「陈屿｜CEO（兼管产品）」  右边是职务不是单元 → 这个节点本身是人
        分不清就返回空的人，只标警，不硬连。
        """
        info = nodes.get(key)
        if not info:
            return cls_default, key, ""
        left, right, kind = split_label(info["label"], people)
        if kind == "dept":
            person = strip_role(right)
            return cls_default, left, person if person in people else ""
        if kind == "person":
            person = strip_role(LEVEL_RE.sub("", left).strip())
            if not right or ROLE_ONLY_RE.match(right) or not person in people:
                return "人员", person, ""
            return cls_default, right, person
        if kind == "unknown":
            warns.append(f"{name}: 节点 {key} 的标签「{info['label']}」分不出谁是人，"
                         f"只当单元处理，没连负责人")
        return cls_default, left, ""

    # ① 节点自己声明的负责关系（「产品｜顾岚」这种写在标签里的，最可信）
    for key, info in nodes.items():
        cls, entity, person = node_entity(key)
        if not person or cls == "人员":
            continue
        triples.append({
            "head": person, "head_type": "人员", "head_id": f"人员:{person}",
            "rel": "负责", "tail": entity, "tail_type": cls, "tail_id": f"{cls}:{entity}",
            "evidence": f"{name}#node={key}", "evidence_kind": "graph_node",
            "docId": doc_id, "raw": info["label"],
        })

    # ①b 标签括号里的职务。原来 strip_role 把括号整段删掉，「林恪（CTO）」只剩林恪，
    #     「林恪是 CTO」这条事实在图上根本没有——12-14 问「公司里谁适合做 CTO」，
    #     它答「图里没登记 CTO」，其实材料写着。丢的不是材料，是解析时的一个括号。
    #     关系名用「担任」，本体里已有 HOLDS_ROLE（成员：担任），不用新开类。
    for key, info in nodes.items():
        job = job_of(info["label"])
        if not job:
            continue
        cls, entity, person = node_entity(key)
        who = person or (entity if cls == "人员" else "")
        if not who:
            continue
        triples.append({
            "head": who, "head_type": "人员", "head_id": f"人员:{who}",
            "rel": "担任", "tail": job, "tail_type": "组织", "tail_id": f"组织:{job}",
            "evidence": f"{name}#node={key}", "evidence_kind": "graph_node",
            "docId": doc_id, "raw": info["label"],
        })

    # ② 箭头。同一个 key 在标签里已经写了负责人，箭头再指一次就是重复，跳过。
    declared = {(t["head_id"], t["tail_id"]) for t in triples}
    for a, b in edges:
        if not nodes.get(b):
            continue
        ca, ea, pa = node_entity(a)
        cb, eb, pb = node_entity(b)
        raw = f"{nodes.get(a,{}).get('label',a)} --> {nodes.get(b,{}).get('label',b)}"

        if ca == "人员":                       # 人指向单元 → 统辖/负责，但标 derived
            if (f"人员:{ea}", f"{cb}:{eb}") in declared:
                continue
            triples.append({
                "head": ea, "head_type": "人员", "head_id": f"人员:{ea}",
                "rel": "负责", "tail": eb, "tail_type": cb, "tail_id": f"{cb}:{eb}",
                "derived": True,   # 从箭头推的：CEO --> 产品 是统辖，
                                   # 不能跟「产品｜顾岚」那条直接负责混为一谈
                "evidence": f"{name}#edge={a}->{b}", "evidence_kind": "graph_node",
                "docId": doc_id, "raw": raw,
            })
        else:
            # 产品架构图的箭头表示请求流向（网关 → 鉴权 → 调度 → 节点），
            # 不是「包含」。照画的写「流向」，归到哪个关系类交给归并那步。
            rel = "包含" if is_org else "流向"
            triples.append({
                "head": ea, "head_type": ca, "head_id": f"{ca}:{ea}",
                "rel": rel, "tail": eb, "tail_type": cb, "tail_id": f"{cb}:{eb}",
                "evidence": f"{name}#edge={a}->{b}", "evidence_kind": "graph_node",
                "docId": doc_id, "raw": raw,
            })
    return triples, warns


def main() -> int:
    ap = argparse.ArgumentParser(description="mermaid 图 → 三元组")
    ap.add_argument("--out", default=DEFAULT_OUT)
    ap.add_argument("--show", action="store_true", help="只打印，不写文件")
    a = ap.parse_args()

    people = load_people()
    files = []
    for dirpath, _d, names in os.walk(RAW):
        for n in sorted(names):
            if n.endswith(".mermaid"):
                files.append(os.path.join(dirpath, n))
    if not files:
        print("没找到 .mermaid 文件")
        return 2

    all_t, all_w = [], []
    for p in files:
        t, w = parse(p, people)
        all_t += t
        all_w += w
        print(f"[{os.path.basename(p)}] → {len(t)} 条")

    if a.show:
        for t in all_t:
            print(f"  {t['head']}({t['head_type']}) -{t['rel']}-> {t['tail']}({t['tail_type']})"
                  f"   {t['evidence']}")
        for w in all_w:
            print("  ⚠", w)
    if not a.show:
        with open(a.out, "w", encoding="utf-8") as f:
            for t in all_t:
                f.write(json.dumps(t, ensure_ascii=False) + "\n")
        print(f"\n写了 {len(all_t)} 条 → {a.out}")
    if all_w:
        print(f"\n⚠ {len(all_w)} 条判不清：")
        for w in all_w[:8]:
            print("  ", w)
    return 0


if __name__ == "__main__":
    sys.exit(main())
