"""V4 工具层：agent 之外的一层，能单独跑、单独测。

为什么要单拎出来
----------------
agent 里直接调函数，出了错分不清三件事：agent 想歪了、工具给错了、数据本来就没有。
今天已经撞过两次「返回空」和「查错了」长得一模一样——许白问合同金额那回，
空结果到底是权限挡的还是压根没有，得翻两遍才看明白。

所以工具先独立成层：CLI 能直接打，打完再包 MCP、再挂给 agent。
挂上去之后 agent 只认签名，不认实现。

三个工具
--------
search_docs(q, role)                       检索原文片段
ask_kg(name, what, reverse, role)          查图谱事实
describe(role)                             图现在长什么样 + 你能看见哪些文档

`describe` 就是上一轮说的「目录」。它不塞进提示词，让 agent 自己问——
图长大了，它返回的就是新的；agent 不用重启，提示词也不用重拼。

自述（note）
-----------
每个返回都带一句为什么是空的、命中了多少条、来自几份文档。
不带这句，空结果就没法解释，agent 会拿「查不到」当结论念出去。

用法
----
  python src_v4/tools_v4.py describe --role 陈屿
  python src_v4/tools_v4.py search "营收对账单 十月 毛利" --role 陈屿
  python src_v4/tools_v4.py kg CT-2026-002 --what 金额 --role 许白
  python src_v4/tools_v4.py kg 齐鲁重装 --reverse --role 陈屿
"""
import json
import os
import re
from datetime import date
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))

import kg_v4                                # noqa: E402
import rows_v4                              # noqa: E402
import search_v4                            # noqa: E402
import semantic_v4                          # noqa: E402

ROLES_PATH = HERE / "roles_v4.json"
TABLE = "v4_chunks"


def load_roles() -> dict:
    return json.loads(ROLES_PATH.read_text(encoding="utf-8"))


_ONT_PATH = HERE.parent / "data" / "v4" / "ontology_v4.json"


def class_zh() -> dict:
    """英文类名 → 中文类名（人员/组织/文档…）。读不到就返回空，显示英文不影响正确性。"""
    try:
        d = json.loads(_ONT_PATH.read_text(encoding="utf-8"))
        return {c["en"]: c["name"] for c in d.get("classes", []) if c.get("en")}
    except Exception:
        return {}


def tags_of(role: str) -> list[str]:
    roles = load_roles()
    if role not in roles:
        raise ValueError(f"没有这个角色：{role}（有 {'、'.join(roles)}）")
    return roles[role].get("visibility") or ["all"]


def _pg():
    import psycopg2
    return psycopg2.connect(dbname=os.environ.get("UL_DB", "selfnotes"), user="postgres")


def _docs_visible(tags: list[str]) -> dict[str, int]:
    """这个角色能看见哪些文档、各几块。查库不查文件——文件会落后于库。"""
    with _pg() as c:
        cur = c.cursor()
        cur.execute(f"SELECT doc_id, visibility, count(*) FROM {TABLE} "
                    "GROUP BY doc_id, visibility")
        rows = cur.fetchall()
    out: dict[str, int] = {}
    for doc, vis, n in rows:
        if set(vis or []) & set(tags):
            out[doc] = out.get(doc, 0) + n
    return out


def _docs_all() -> list[str]:
    with _pg() as c:
        cur = c.cursor()
        cur.execute(f"SELECT DISTINCT doc_id FROM {TABLE} ORDER BY doc_id")
        return [r[0] for r in cur.fetchall()]


# ══════════════════════════════════ 工具
def tool_search(q: str, role: str, k: int = 4) -> dict:
    tags = tags_of(role)
    try:
        visible = _docs_visible(tags)
    except Exception as e:
        visible = {}
        vis_err = f"{type(e).__name__}: {e}"
    else:
        vis_err = ""
    hits = search_v4.search(q, k=k, table=TABLE, rerank="auto", visible=tags)

    docs = sorted({h["doc_id"] for h in hits})
    if not hits:
        note = (f"在你可见的 {len(visible)} 份文档里没有匹配。"
                if visible else "可见文档列表都取不到，这次检索不算数。")
    else:
        note = f"命中 {len(hits)} 条，来自 {len(docs)} 份文档：{'、'.join(docs)}。"
    if vis_err:
        note += f"（文档清单没读到：{vis_err}）"
    return {"tool": "search_docs", "query": q, "role": role, "visible_tags": tags,
            "n": len(hits), "note": note,
            "hits": [{"doc": h["doc_id"], "section": h.get("section", ""),
                      "text": (h["text"] or "").strip()[:600]} for h in hits]}


def tool_rows(contains: str, role: str, doc: str | None = None, limit: int = 20) -> dict:
    """全量捞行：正文含 contains 的表格行，一条不少（检索只回 k 条，这个不截）。"""
    tags = tags_of(role)
    d = rows_v4.find(contains, tags, doc=doc, limit=limit)
    d.update({"tool": "find_rows", "role": role})
    return d


def tool_agg(metric: str, role: str, op: str = "sum", where: str = "",
             group_by: str = "", doc: str | None = None) -> dict:
    """按列算：合计、平均、最大最小、计数。算的是表里的行，不是图上单条事实。"""
    tags = tags_of(role)
    d = rows_v4.aggregate(metric, tags, op=op, where=where, group_by=group_by, doc=doc)
    d.update({"tool": "aggregate", "role": role})
    return d


def tool_kg(name: str, role: str, what: str | None = None, reverse: bool = False) -> dict:
    tags = tags_of(role)
    # 只有 exec 层才知道「有东西被挡了」。对别人说这句话等于承认那条事实存在——
    # 许白不该知道「这份合同还有一条金额我看不到」，知道它存在就已经越界了。
    privileged = "exec" in tags
    ents = kg_v4.find_entity(name, limit=3)
    guess = ""
    if not ents:
        # 名字没中不等于图里没有：写错一个字（齐鲁重工/齐鲁重装）、
        # 或者问的是个描述（「那家做机床的客户」）。走一遍语义层的链接，
        # 拿到的只是**候选**，所以在自述里必须写明是猜的。
        lk = semantic_v4.link(name, use_vec=True)
        cand = lk["subject"][:2]
        if cand:
            ents = [{"name": c["name"], "cls": "", "key": "",
                     "label": c["label"]} for c in cand]
            guess = "；".join(f"「{c['name']}」{c['why'] or '名字相近'}" for c in cand)
            name = cand[0]["name"]
    if not ents:
        return {"tool": "ask_kg", "query": name, "role": role, "n": 0,
                "note": f"图里没有叫「{name}」的实体，也没找到写法相近的。",
                "facts": []}
    rows = kg_v4.facts(name, what, reverse=reverse, limit=15, visible=tags,
                            per_kind=4)
    # 只有入边、没有出边的实体：部门、岗位这种最典型——「CTO」名下没有它指向谁，
    # 事实全是别人指向它（林恪 担任 CTO）。只查出边就会返回 n=0，
    # 看起来像「图里没登记 CTO」，其实登记了。12-14 就是这么答错的。
    # 只在出边为空时补一次入边，正常实体一条不多。
    flipped = False
    if not rows and not reverse:
        rows = kg_v4.facts(name, what, reverse=True, limit=15, visible=tags,
                                per_kind=4)
        flipped = bool(rows)
    # 只有 exec 才多查一次算「被挡了几条」；别人连这次查询都不做，
    # 省一次往返，也少一个可能被问出来的数字。
    if privileged:
        all_rows = kg_v4.facts(name, what, reverse=reverse, limit=15, visible=None,
                               per_kind=4)
        blocked = len(all_rows) - len(rows)
    else:
        blocked = 0

    head = "、".join(f"{e['name']}[{e['label'].replace('V4_','')}]" for e in ents)
    if not rows:
        note = f"找到 {head}，"
        note += (f"它有 {blocked} 条事实超出你的可见范围，未列出。"
                 if blocked > 0 else "但它名下没有匹配的事实。")
    else:
        note = f"找到 {head}，{len(rows)} 条事实。"
        if flipped:
            note += "（这些是指向它的——谁担任它、谁管它；不是它指向别人。）"
        if blocked > 0:
            note += f"另有 {blocked} 条超出你的可见范围，未列出。"
    if guess:
        note += f"（图里没有原名，这几个是猜的：{guess}。对不上就说对不上，别当确认。）"
    return {"tool": "ask_kg", "query": name, "what": what, "reverse": reverse,
            "role": role, "visible_tags": tags, "n": len(rows), "note": note,
            "entities": ents,
            "facts": [{"subject": r["subject"], "rel": r["rel"], "object": r["object"],
                       "source": kg_v4.humanize_evidence(r["ev"], r["ek"])} for r in rows]}


_DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")
_NUM_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(万|亿)?")


def _months_in(q: str) -> float:
    """这个季度到今天过了几个月——用来把份数折成月均节奏。

    不折就比是错的：Q3 是整整三个月，Q4 到今天只过了两个多月，
    直接拿 8 份比 5 份会得出「慢了」，拿总金额比又会得出「快了」。12-13
    它就是这么下的判断（说 Q4 快于 Q3），其实份数月均是 2.67 → 2.06。
    """
    if not q:
        return 0.0
    today = date.today()
    y, qq = int(q[:4]), int(q[-1])
    start_m = (qq - 1) * 3 + 1
    if (today.year, today.month) < (y, start_m):
        return 0.0
    end_m = start_m + 2
    if today.year == y and today.month <= end_m:
        return (today.month - start_m) + today.day / 30.0
    return 3.0


def _quarter(d: str) -> str:
    """2026-12-09 → 2026Q4。日期格式不统一，只取年月。"""
    m = re.match(r"(\d{4})[-/年](\d{1,2})", (d or "").strip())
    if not m:
        return ""
    return f"{m.group(1)}Q{(int(m.group(2)) - 1) // 3 + 1}"


def _date_of(ev: str) -> str:
    """从证据原文里找日期。节点上没有日期属性（12-11 试算过），只能从原话里捞。"""
    m = _DATE_RE.search(ev or "")
    return m.group(0) if m else ""


def _num_in(s: str) -> float | None:
    m = _NUM_RE.search((s or "").replace(",", ""))
    if not m:
        return None
    v = float(m.group(1))
    if m.group(2) == "万":
        v *= 10000
    elif m.group(2) == "亿":
        v *= 100000000
    return v


def tool_profile(name: str, role: str, limit: int = 200) -> dict:
    """一跳全量：某个实体名下所有事实，按关系类分组，每条带出处和日期。

    跟 ask_kg 的区别：ask_kg 平铺、默认 15 条；profile 是「看这个人/这家公司的全部档案」。
    12-11 试算过许白一跳 22 条边、11 种关系——15 条装不下，按关系分组才看得出形状。
    """
    tags = tags_of(role)
    ents = kg_v4.find_entity(name, limit=3)
    guess = ""
    if not ents:
        lk = semantic_v4.link(name, use_vec=True)
        cand = lk["subject"][:2]
        if cand:
            ents = [{"name": c["name"], "cls": "", "key": "", "label": c["label"]} for c in cand]
            guess = "；".join(f"「{c['name']}」{c['why'] or '名字相近'}" for c in cand)
            name = cand[0]["name"]
    if not ents:
        return {"tool": "profile", "query": name, "role": role, "n": 0,
                "note": f"图里没有叫「{name}」的实体，也没找到写法相近的。", "groups": []}

    rows = kg_v4.facts(name, None, limit=limit, visible=tags)
    groups: dict[str, list[dict]] = {}
    for r in rows:
        groups.setdefault(r["rel"], []).append({
            "rel": r["rel"], "object": r["object"],
            "date": _date_of(r["ev"]),
            "source": kg_v4.humanize_evidence(r["ev"], r["ek"])})
    out = [{"rel": k, "n": len(v), "items": v}
           for k, v in sorted(groups.items(), key=lambda kv: -len(kv[1]))]
    head = "、".join(f"{e['name']}[{e['label'].replace('V4_', '')}]" for e in ents)
    note = f"找到 {head}，一跳共 {len(rows)} 条事实、{len(groups)} 种关系。"
    if guess:
        note += f"（图里没有原名，这几个是猜的：{guess}）"
    if len(rows) >= limit:
        note += f"　到上限 {limit} 条了，可能还有。"
    return {"tool": "profile", "query": name, "role": role, "n": len(rows),
            "note": note, "entities": ents, "groups": out}


def tool_compare(names: str, dimension: str, role: str) -> dict:
    """横向对照：几个实体在同一个维度上各是什么。

    dimension 用原谓词收窄（职级 / 部门 / 合同金额 / 归属）。
    给不出维度就列全部，让调用方自己挑。
    「好」没有参照时，同职级/同部门横着摆是最接近参照的东西。
    """
    tags = tags_of(role)
    who = [s.strip() for s in re.split(r"[,，、;；]", names or "") if s.strip()]
    if not who:
        return {"tool": "compare", "role": role, "n": 0,
                "note": "没给要比的实体。用逗号隔开几个名字。", "cols": []}
    cols = []
    for n in who:
        rows = kg_v4.facts(n, dimension or None, limit=50, visible=tags)
        cols.append({"name": n, "n": len(rows),
                     "facts": [{"rel": r["rel"], "object": r["object"],
                                "date": _date_of(r["ev"]),
                                "source": kg_v4.humanize_evidence(r["ev"], r["ek"])}
                               for r in rows]})
    note = f"{len(who)} 个实体、维度「{dimension or '全部'}」。"
    empty = [c["name"] for c in cols if not c["n"]]
    if empty:
        note += f" 这几个在图上没有这个维度的事实：{'、'.join(empty)}。"
    return {"tool": "compare", "dimension": dimension, "role": role,
            "n": len(who), "note": note, "cols": cols}


def tool_verify(claim: str, role: str, metric: str = "", where: str = "",
                doc: str | None = None, op: str = "count") -> dict:
    """只读地验一个数：拿去表里按列重算一遍，跟这个说法比。

    这是 agent 最常用、之前没有的那只手——它算完一个数，想再核一次，
    以前只能再搜一遍原文（看到的还是同一个数），现在能拿表重算。
    """
    tags = tags_of(role)
    if not metric:
        return {"tool": "verify", "claim": claim, "role": role, "ok": None,
                "note": "只给了一个数、没给列名，表上算不出来。metric 说要按哪一列算。"}
    d = rows_v4.aggregate(metric, tags, op=op, where=where, doc=doc)
    if d.get("error"):
        return {"tool": "verify", "claim": claim, "role": role, "ok": None,
                "note": d["error"], "aggregate": d}
    want = _num_in(claim)
    got = d.get("值")
    if want is None:
        return {"tool": "verify", "claim": claim, "role": role, "ok": None,
                "note": f"说法里没认出数字。表上按 {metric} 算出来是 {got}。",
                "aggregate": d}
    ok = abs(float(got) - want) <= max(abs(want) * 0.01, 1e-9)
    return {"tool": "verify", "claim": claim, "role": role, "ok": ok,
            "claim_value": want, "table_value": got, "unit": d.get("单位", ""),
            "note": (f"对上了：表上 {metric} 是 {got}{d.get('单位', '')}。"
                     if ok else
                     f"对不上：说法是 {want:g}，表上按 {metric} 算出来是 {got}{d.get('单位', '')}。"
                     "先看是不是口径（列、where、范围）不一样。"),
            "aggregate": d}


def _pick(kv: dict, kw: str) -> str:
    """按关键词模糊取一列（「金额」能命中「合同金额(万元)」）。"""
    for k, v in (kv or {}).items():
        if kw in k:
            return str(v)
    return ""


def tool_assess(name: str, role: str, limit: int = 120) -> dict:
    """把一个人 / 一家客户的「能算的维度」一次算完，判断留给调用方。

    为什么需要它：profile 只列一跳事实。问「苏禾表现如何」，一跳只说得出
    「18 份合同」，说不出「合计 1205 万、最近一单 11 月、名下 6 个客户里 1 个已到期」——
    后半截要跨表聚合，agent 自己算不出来，于是只能答「无考核记录」。
    12-13 他就是这么被卡住的：不是没数据，是没有把数据算成维度的这只手。

    **它不下结论**，只把能算的算出来。好坏要拿同职级/同部门的参照去比（compare）。
    """
    tags = tags_of(role)
    prof = tool_profile(name, role)
    if not prof.get("n"):
        return {"tool": "assess", "name": name, "role": role, "n": 0,
                "note": prof.get("note", ""), "dims": {}}

    rows = rows_v4.find(name, tags, limit=limit).get("rows") or []
    by_doc: dict[str, list[dict]] = {}
    for r in rows:
        by_doc.setdefault(r["文档"], []).append(r)

    dims: dict[str, dict] = {}

    ct = [r for d, rs in by_doc.items() if "合同清单" in d for r in rs]
    if ct:
        money, dates, custs, states = [], [], set(), {}
        byq_cnt: dict[str, int] = {}
        byq_money: dict[str, float] = {}
        for r in ct:
            kv = rows_v4.parse_row(r["原文"]) or {}
            v = rows_v4.num(_pick(kv, "金额"))
            d = _pick(kv, "开始日期") or _pick(kv, "签约日期")
            c = _pick(kv, "客户名称")
            st = _pick(kv, "状态")
            if v is not None:
                money.append(v)
            if d:
                dates.append(d)
                q = _quarter(d)
                if q:
                    byq_cnt[q] = byq_cnt.get(q, 0) + 1
                    if v is not None:
                        byq_money[q] = round(byq_money.get(q, 0) + v, 1)
            if c:
                custs.add(c)
            if st:
                states[st] = states.get(st, 0) + 1
        dim = {"份数": len(ct), "金额合计万元": round(sum(money), 1),
               "有金额的行": len(money), "客户数": len(custs),
               "状态分布": states,
               "最早": min(dates) if dates else "",
               "最近": max(dates) if dates else "",
               "出处": ct[0]["出处"],
               "口径": "按「签署人」记，不等于这些客户现在归他管"}
        # 趋势：「最近表现如何」一半问的是这个。12-13 只能说出「最近一单 12-09」，
        # 说不出下半年比上半年多还是少——表里明明有日期，是我没切。
        if len(byq_cnt) >= 2:
            qs = sorted(byq_cnt)
            dim["按季度份数"] = {q: byq_cnt[q] for q in qs}
            dim["按季度金额万元"] = {q: byq_money.get(q, 0) for q in qs}
            a, b = qs[-2], qs[-1]
            ma, mb = byq_cnt[a] / _months_in(a), byq_cnt[b] / _months_in(b)
            va, vb = byq_money.get(a, 0) / _months_in(a), byq_money.get(b, 0) / _months_in(b)
            dq = (mb - ma) / ma * 100 if ma else 0
            dv = (vb - va) / va * 100 if va else 0
            # 直接把结论串写好给它抄。12-13 两轮都栽在这：月均份数明明给了，
            # 它还是按绝对份数说「逐季走高」——数摆在眼前，它挑对自己有利的那边。
            dim["最近两季"] = (f"{a} 月均 {ma:.2f} 份 {va:.1f} 万 → "
                             f"{b} 月均 {mb:.2f} 份 {vb:.1f} 万"
                             f"（份数 {dq:+.0f}%、金额 {dv:+.0f}%）")
            if dq * dv < 0:
                dim["一句话"] = ("份数降、金额升（或反过来）——就是「单子少了但单笔大了」这种形状，"
                              "要原样说出来，不许只挑一边讲")
            else:
                dim["一句话"] = ("份数和金额同向：同升是加速，同降是放缓；幅度很小就说持平")
            # 折算成「每月份数/每月金额」——不折的话没法比，一季三个月跟两个多月比是错的
            dim["月均份数"] = {q: round(byq_cnt[q] / _months_in(q), 2)
                           for q in qs if _months_in(q) > 0}
            dim["月均金额万元"] = {q: round(byq_money.get(q, 0) / _months_in(q), 1)
                              for q in qs if _months_in(q) > 0}
            dim["注意"] = ("最后一季还没走完，**直接比份数是错的**——看「月均份数」那一项。"
                          "上个月均高就是快，低就是慢；持平就说持平，别硬挑一边。")
        dims["签单"] = dim

    kh = [r for d, rs in by_doc.items() if "客户清单" in d for r in rs]
    if kh:
        st: dict[str, int] = {}
        for r in kh:
            kv = rows_v4.parse_row(r["原文"]) or {}
            s = _pick(kv, "状态") or "（无状态列）"
            st[s] = st.get(s, 0) + 1
        dims["客户"] = {"客户数": len(kh), "状态分布": st, "出处": kh[0]["出处"]}

    fu = [r for d, rs in by_doc.items() if "跟进记录" in d for r in rs]
    if fu:
        ds = []
        for r in fu:
            kv = rows_v4.parse_row(r["原文"]) or {}
            d = _pick(kv, "date") or _pick(kv, "日期")
            if d:
                ds.append(d)
        dims["跟进"] = {"条数": len(fu),
                        "最早": min(ds) if ds else "", "最近": max(ds) if ds else "",
                        "出处": fu[0]["出处"]}

    rk = [r for d, rs in by_doc.items() if "风险" in d for r in rs]
    if rk:
        lv: dict[str, int] = {}
        for r in rk:
            kv = rows_v4.parse_row(r["原文"]) or {}
            k = _pick(kv, "等级") or _pick(kv, "级别") or "（无等级列）"
            lv[k] = lv.get(k, 0) + 1
        dims["风险"] = {"涉及行数": len(rk), "等级分布": lv, "出处": rk[0]["出处"]}

    # 同级参照：评价一定要有参照，而「谁是同级」它要翻花名册好几遍才敢确认。
    # 12-13 苏禾那题它翻了五次（ask_kg×2、ask×2、find_rows）才得出「M2 只有她一人」。
    try:
        hr = rows_v4.load(tags, "员工花名册_2026-12.xlsx", rows_only=True)
    except Exception:
        hr = []
    if hr:
        people, dept, lvl = [], "", ""
        for b in hr:
            kv = rows_v4.parse_row(b.get("text") or "") or {}
            n = _pick(kv, "姓名")
            if not n:
                continue
            d, l = _pick(kv, "部门"), _pick(kv, "职级")
            people.append((n, d, l, _pick(kv, "状态")))
            if n == name:
                dept, lvl = d, l
        if dept and lvl:
            same_dept = [p[0] for p in people
                         if p[1] == dept and p[2] == lvl and p[0] != name]
            same_lvl = [f"{p[0]}({p[1]})" for p in people if p[2] == lvl and p[0] != name]
            dims["同级"] = {
                "部门": dept, "职级": lvl,
                "同部门同职级": same_dept if same_dept else "没有，同级只有他自己",
                "同职级全公司": same_lvl[:12],
                "说明": ("同部门同职级的人才算真参照；没有的话只能跨部门横比，"
                         "或者跟他自己的时间线比（早期 vs 最近）。别再翻花名册确认这事了。"),
            }

    # 通用时间线：不只合同，任何实体都适用（项目、PR、客户都能问「最近有没有动」）。
    dated = []
    for r in rows:
        kv = rows_v4.parse_row(r["原文"]) or {}
        for k, v in kv.items():
            if "日期" in k or k.lower() == "date":
                m = _DATE_RE.search(str(v))
                if m:
                    dated.append((m.group(0), r["文档"]))
                    break
    if dated:
        dated.sort()
        qc: dict[str, int] = {}
        for d, _doc in dated:
            q = _quarter(d)
            qc[q] = qc.get(q, 0) + 1
        dims["时间线"] = {"有日期的行": len(dated),
                          "最早": dated[0][0], "最近": dated[-1][0],
                          "按季度条数": {k: qc[k] for k in sorted(qc)},
                          "说明": "「最近有没有动、是变多还是变少」看这一维；最后那个季度可能没走完"}

    # 一跳事实本身也是一维：职级、上级、下属都在里面
    if prof.get("groups"):
        dims["档案"] = {"关系数": prof["n"], "关系种类": len(prof["groups"]),
                        "前三种": [f"{g['rel']}×{g['n']}" for g in prof["groups"][:3]]}

    used = ("合同清单", "客户清单", "跟进记录", "风险")
    also = sorted(d for d in by_doc if not any(w in d for w in used))

    note = f"{name}：{len(rows)} 行材料散在 {len(by_doc)} 份文件里。"
    note += ("能算的维度都在 dims（照表算的，不是图上登记的单条事实）。" if dims
             else "这些文件里没有能按列聚合的东西。")
    note += "**这里只给数，不下判断**——要说好坏，拿 compare 摆同职级/同部门的参照。"
    note += "这些表已经替他全捞过一遍了，**别再用 find_rows 捞同一个名字**，那是白花一次往返。"
    if also:
        note += f" 另外这些文件也提到他，要不要深挖你自己定：{'、'.join(also)}。"
    return {"tool": "assess", "name": name, "role": role, "n": len(rows),
            "note": note, "dims": dims, "also_in": also}


def tool_ask(q: str, role: str) -> dict:
    """问题级语义计算：问句 → 实体 + 意图 → 图上算出来的数。

    跟 ask_kg 的分工：
      ask_kg   你**已经知道**要查谁（「齐鲁重装」），查它名下的事实。
      ask      你只知道**问的是什么**（「公司有哪些部门」「公司有多少人」），
               让这一层去认实体、判意图、走两跳。

    「组织 58」那种混装类的问题只有这条路答得出来：部门不是按标签分的，
    是按「人『属于』哪个 Org」分的。
    """
    tags = tags_of(role)
    r = semantic_v4.compute(q, tags)
    return {"tool": "ask", "query": q, "role": role, "visible_tags": tags,
            "intent": r.get("intent") or "",
            "entities": [{"name": e["name"], "label": e["label"].replace("V4_", ""),
                          "how": e["how"], "why": e["why"]} for e in r.get("entities") or []],
            "attrs": [a["name"] for a in r.get("attrs") or []],
            "rows": r.get("rows") or [], "extra": r.get("extra") or [],
            "note": r.get("note", "")}


def tool_describe(role: str) -> dict:
    """图的形状 + 你能看见的文档。这就是「目录」：让 agent 问，而不是硬塞。"""
    tags = tags_of(role)
    try:
        visible = _docs_visible(tags)
        # 「存在几份你没权限的文档、分别叫什么」本身就是信息。只有 exec 层给。
        hidden = ([d for d in _docs_all() if d not in visible]
                  if "exec" in tags else [])
    except Exception as e:
        visible, hidden = {}, []
        doc_err = f"{type(e).__name__}: {e}"
    else:
        doc_err = ""

    try:
        with kg_v4._driver().session() as s:
            cls = s.run("""MATCH (n) WHERE any(l IN labels(n) WHERE l STARTS WITH 'V4_')
                           RETURN [l IN labels(n) WHERE l STARTS WITH 'V4_'][0] AS c, count(*) AS n
                           ORDER BY n DESC""").data()
            rel = s.run("""MATCH (a)-[r]->(b) WHERE any(l IN labels(a) WHERE l STARTS WITH 'V4_')
                           RETURN coalesce(r.raw_rel, type(r)) AS r, count(*) AS n
                           ORDER BY n DESC""").data()
    except Exception as e:
        return {"tool": "describe", "role": role, "error": f"{type(e).__name__}: {e}",
                "note": "图连不上，这次目录没取到。不等于图是空的。"}

    return {"tool": "describe", "role": role, "visible_tags": tags,
            "classes": [{"cls": (zh := class_zh()).get(e, e), "en": e, "n": x["n"]}
                        for x in cls for e in [x["c"].replace("V4_", "")]],
            "predicates": [{"rel": x["r"], "n": x["n"]} for x in rel],
            "docs_visible": visible, "docs_hidden": hidden,
            "note": (f"{len(cls)} 个类、{len(rel)} 种谓词、"
                     f"你能看 {len(visible)} 份文档（还有 {len(hidden)} 份没权限）。"
                     "这是现查的，库里有新的它就变；没列到的≠没有。"
                     + (f"（文档清单没读到：{doc_err}）" if doc_err else ""))}


# ══════════════════════════════════ CLI
def _print(d: dict) -> None:
    t = d.get("tool")
    print(f"[{t}] {d.get('role')}  标签={d.get('visible_tags')}")
    if d.get("error"):
        print(f"  错误：{d['error']}")
    print(f"  自述：{d.get('note')}")
    if t == "search_docs":
        for i, h in enumerate(d["hits"], 1):
            print(f"  [{i}] {h['doc']}｜{(h['section'] or '')[:20]}")
            print(f"      {h['text'][:220]}")
    elif t == "ask_kg":
        for f in d["facts"]:
            print(f"  {f['subject']} {f['rel']} {f['object']}　← {f['source']}")
    elif t == "ask":
        if d["entities"]:
            print("  主体：" + "、".join(
                f"{e['name']}[{e['label']}]" + ("" if e["how"] == "exact" else f"（猜:{e['how']}）")
                for e in d["entities"]))
        print(f"  意图：{d['intent'] or '（未识别）'}")
        for row in d["rows"][:15]:
            print("  " + " | ".join(f"{k}={v}" for k, v in row.items()))
    elif t == "describe":
        print("  类：" + "｜".join(f"{c['cls']} {c['n']}" for c in d["classes"]))
        print("  谓词（前 20）：" + "｜".join(f"{p['rel']} {p['n']}" for p in d["predicates"][:20]))
        print("  可看文档：" + "｜".join(f"{k}({v})" for k, v in d["docs_visible"].items()))
        if d["docs_hidden"]:
            print("  看不到：" + "｜".join(d["docs_hidden"]))


def main() -> int:
    argv = sys.argv[1:]
    if not argv:
        print(__doc__)
        return 1
    cmd = argv[0]
    role = "陈屿"
    rest: list[str] = []
    what = None
    reverse = False
    group = ""
    i = 1
    while i < len(argv):
        a = argv[i]
        if a == "--role":
            role = argv[i + 1]; i += 2
        elif a == "--what":
            what = argv[i + 1]; i += 2
        elif a == "--group":
            group = argv[i + 1]; i += 2
        elif a == "--reverse":
            reverse = True; i += 1
        else:
            rest.append(a); i += 1

    if cmd == "describe":
        _print(tool_describe(role))
    elif cmd == "search":
        _print(tool_search(" ".join(rest), role))
    elif cmd == "kg":
        _print(tool_kg(" ".join(rest), role, what=what, reverse=reverse))
    elif cmd == "ask":
        _print(tool_ask(" ".join(rest), role))
    elif cmd == "rows":
        _print(tool_rows(" ".join(rest), role, doc=what or None))
    elif cmd == "agg":
        _print(tool_agg(rest[0] if rest else "", role,
                        op=(rest[1] if len(rest) > 1 else "sum"),
                        where=what or "", group_by=group or ""))
    else:
        print(__doc__)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
