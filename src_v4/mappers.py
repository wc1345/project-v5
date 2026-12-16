# -*- coding: utf-8 -*-
"""V4 结构化通道：表格里的一行 → 一批三元组。

V3 只有一条通道：所有事实都藏在文字里，交给模型抽。
V4 有一半事实本来就在表格里——花名册的一行就是一条事实：
    emp_code  name   dept_code  position   hire_date
    EMP-0001  田超   DEP-001    CEO        2026-03-11
让模型去「抽取」它，是拿猜换准。这个文件负责另一半：**按写死的规则映射**。

输出跟 V3 的 triples_raw.jsonl 同一种形状（多两个字段），好让两条通道
进同一个校验器、同一套本体、同一张图。

    {"head": "田超", "head_type": "人员", "rel": "属于",
     "tail": "DEP-001", "tail_type": "组织",
     "evidence": "员工花名册_2026-12.xlsx#row=2",
     "evidence_kind": "row",
     "raw": "emp_code=EMP-0001; name=田超; ..."}

两个跟 V3 不一样的地方，都是刻意的：

1. **evidence 是「哪份文件第几行」，不是原文引用。** 表格没有「原句」。
   带上 evidence_kind="row"，下游校验器看到 row 就回表格对行，
   不要拿它去 doc 里搜（会搜不到，误判成编造）。
2. **不做同义合并。** 「恒远制造 / 恒远 / 恒远制造集团」故意原样留着——
   那是跨源对齐的考题。映射器只负责把每行照实摊成边，
   合并是实体解析的活，在它之后。

用法：
    python src_v4/mappers.py --list
    python src_v4/mappers.py --mapping 员工花名册 --check      # 只查配置覆盖了哪些列
    python src_v4/mappers.py --mapping 员工花名册 --out x.jsonl
    python src_v4/mappers.py --all --out data/v4/triples_struct.jsonl
"""
from __future__ import annotations

import argparse
import csv
import io
import json
import os
import re
import sys
from dataclasses import dataclass, field

# GBK 控制台打中文/✓ 会崩——V3 的 pipeline.py 就栽在这上面（本体都写成功了，死在最后一行 print）
sys.stdout.reconfigure(errors="replace")
sys.stderr.reconfigure(errors="replace")

HERE = os.path.dirname(os.path.abspath(__file__))
MAP_DIR = os.path.join(HERE, "mappings")


# ---------------------------------------------------------------- 读表
@dataclass
class Sheet:
    """一个表格文件读平之后的样子：表头 + 行。"""
    path: str
    name: str          # 文件名（不带路径），写进 evidence
    headers: list[str]
    rows: list[dict]

    def __len__(self):
        return len(self.rows)


def _open_text(path: str) -> str:
    raw = open(path, "rb").read()
    for enc in ("utf-8-sig", "utf-8", "gbk", "gb18030"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    raise SystemExit(f"读不出编码：{path}")


def read_sheet(path: str, array_key: str = "") -> Sheet:
    ext = path.rsplit(".", 1)[-1].lower()
    name = os.path.basename(path)
    if ext == "xlsx":
        try:
            import openpyxl
        except ImportError:
            raise SystemExit("需要 openpyxl：E:\\项目\\.venv\\Scripts\\python.exe 里有")
        wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
        ws = wb.worksheets[0]
        it = ws.iter_rows(values_only=True)
        try:
            headers = [str(h).strip() if h is not None else "" for h in next(it)]
        except StopIteration:
            return Sheet(path, name, [], [])
        rows = []
        for raw in it:
            if all(v is None or str(v).strip() == "" for v in raw):
                continue
            rows.append({h: raw[i] if i < len(raw) else None
                         for i, h in enumerate(headers)})
        return Sheet(path, name, headers, rows)

    if ext == "csv":
        text = _open_text(path)
        rd = list(csv.DictReader(io.StringIO(text)))
        headers = list(rd[0].keys()) if rd else []
        return Sheet(path, name, headers, rd)

    if ext == "json":
        data = json.loads(_open_text(path))
        if isinstance(data, dict):
            # 顶层是对象时，记录藏在哪个键下面。配置里给了 array_key 就只认它，
            # 不然按常见名猜（V4 的销售漏斗是 {"stages": [...]}，招聘计划是 {"positions": [...]}）
            keys = [array_key] if array_key else \
                ("records", "items", "rows", "data", "stages", "positions", "list")
            for k in keys:
                if isinstance(data.get(k), list):
                    data = data[k]
                    break
        if not isinstance(data, list) or not data:
            raise SystemExit(f"{name}：json 里没找到记录数组（试过 {keys}）")
        headers = list(data[0].keys())
        return Sheet(path, name, headers, data)

    raise SystemExit(f"不认识的表格类型：{ext}")


# ---------------------------------------------------------------- 值处理
def norm(v) -> str | None:
    """表格里的一个格 → 干净的字符串。空就是 None，不编。"""
    if v is None:
        return None
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        # 122.0 写成 "122"，122.5 保留小数
        return str(int(v)) if float(v).is_integer() else str(v)
    s = str(v).strip()
    return s or None


_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}")


def is_date(s: str) -> bool:
    return bool(_DATE_RE.match(s))


def is_number(s: str) -> bool:
    try:
        float(s.replace(",", ""))
        return True
    except ValueError:
        return False


def node_key(cls_en: str, key: str) -> str:
    """节点 id：类型 + 主键。可复现，重跑不会多出一份。

    用编码（emp_code / cust_code）当主键优先，没有才退回名字——
    编码干净、名字脏（「陈屿 / 陈总」），拿名字当 id 一改称呼就断链。
    """
    return f"{cls_en}:{key.strip()}"


# ---------------------------------------------------------------- 映射
@dataclass
class EdgeRule:
    rel_zh: str          # 中文关系名，跟 V3 的 rel 一个口径
    target_class: str    # 目标实体类的中文名
    from_col: str        # 源：本行的哪一列
    target_col: str = "" # 目标：本行的哪一列（空 = from_col 就是要挂上去的值）
    as_value: bool = False   # True = 直接建成一个值节点，不去查别的表


@dataclass
class Mapping:
    key: str
    title: str
    match: str                     # 文件名匹配（子串或 glob）
    root_class: str                # 本行主体的实体类（中文名）
    id_col: str                    # 主键列（写进节点 id）
    name_col: str                  # 显示名（图上的 name）
    rel_zh: str                    # 主体 --rel--> 某些值
    # 摊成 主体-rel-值。元素可以是 "列名"（用 rel_zh），也可以是 {"col": 列名, "rel": 谓词}
    value_cols: list = field(default_factory=list)
    edges: list[EdgeRule] = field(default_factory=list)   # 指向别的实体的边
    owner_col: str = ""            # 「谁负责」这类带归属的列
    notes: str = ""
    # 下面三个是 12-10 补的：V4 真数据里有几种表不是「一列主键」的形状
    id_cols: list = field(default_factory=list)   # 复合主键：月份+产品线 拼起来才是唯一
    id_from_row: bool = False      # 明细账（GPU 账单）没有业务主键，用行号
    array_key: str = ""            # json 顶层对象里，记录数组的键名
    ignore_cols: list = field(default_factory=list)  # 故意不抽的列（脏名字留证），不算漏覆盖


def load_mappings() -> dict[str, Mapping]:
    out: dict[str, Mapping] = {}
    if not os.path.isdir(MAP_DIR):
        return out
    for f in sorted(os.listdir(MAP_DIR)):
        if not f.endswith(".json"):
            continue
        d = json.load(open(os.path.join(MAP_DIR, f), encoding="utf-8"))
        for m in d.get("mappings", [d]):
            edges = [EdgeRule(**e) for e in m.get("edges", [])]
            vcols = []
            for v in m.get("value_cols", []):
                if isinstance(v, str):
                    vcols.append((v, m.get("rel_zh", "包含")))
                else:
                    vcols.append((v["col"], v.get("rel") or m.get("rel_zh", "包含")))
            out[m["key"]] = Mapping(
                key=m["key"], title=m.get("title", m["key"]), match=m["match"],
                root_class=m["root_class"], id_col=m["id_col"], name_col=m["name_col"],
                rel_zh=m.get("rel_zh", "包含"), value_cols=vcols,
                edges=edges, owner_col=m.get("owner_col", ""),
                notes=m.get("notes", ""),
                id_cols=m.get("id_cols", []) or [], id_from_row=bool(m.get("id_from_row")),
                array_key=m.get("array_key", "") or "",
                ignore_cols=m.get("ignore_cols", []) or [])
    return out


def find_sheets(mp: Mapping, roots: list[str]) -> list[str]:
    """匹配到**全部**文件，不是第一份。

    12-13 之前只 return 第一份：GPU账单_2026-11.csv 排前面，12 月那份
    直接被吞掉——图里 11 月 270 条边，12 月 0 条，一声不响。按月加的表
    都会撞这个，不只是 GPU。
    """
    hits: list[str] = []
    for root in roots:
        for dirpath, _dirs, files in os.walk(root):
            for f in sorted(files):
                if mp.match in f:
                    p = os.path.join(dirpath, f)
                    if p not in hits:
                        hits.append(p)
    if not hits:
        raise SystemExit(f"[{mp.key}] 没找到匹配 {mp.match!r} 的文件")
    return sorted(hits)


def find_sheet(mp: Mapping, roots: list[str]) -> str:
    """兼容旧调用：只要第一份。"""
    return find_sheets(mp, roots)[0]


def map_sheet(mp: Mapping, sh: Sheet, doc_id: str) -> tuple[list[dict], list[str]]:
    """一张表 → 三元组。返回 (triples, warnings)。"""
    triples: list[dict] = []
    warns: list[str] = []

    missing = [c for c in [mp.id_col, mp.name_col, *mp.id_cols,
                           *(c for c, _ in mp.value_cols),
                           *(e.from_col for e in mp.edges if e.from_col)]
               if c and c not in sh.headers]
    if missing:
        raise SystemExit(f"[{mp.key}] {sh.name} 缺列：{missing}\n实际列：{sh.headers}")

    for i, row in enumerate(sh.rows, start=2):   # 2 = 第一行数据（1 是表头）
        if mp.id_from_row:
            key = f"{sh.name}#{i}"               # 明细账没有业务主键：行号就是它的身份
        elif mp.id_cols:
            key = "|".join(norm(row.get(c)) or "" for c in mp.id_cols)   # 复合键
        else:
            key = norm(row.get(mp.id_col))
        name = norm(row.get(mp.name_col))
        if not key or not name:
            warns.append(f"{sh.name}#row={i} 主键或名字是空的，跳过")
            continue

        head_id = node_key(mp.root_class, key)
        evidence = f"{sh.name}#row={i}"
        raw = "; ".join(f"{k}={norm(v)}" for k, v in row.items() if norm(v) is not None)

        def emit(rel, tail, tail_class, extra=None):
            t = {"head": name, "head_type": mp.root_class,
                 "head_id": head_id,
                 "rel": rel, "tail": tail, "tail_type": tail_class,
                 "tail_id": extra or (node_key(tail_class, tail) if tail_class else ""),
                 "evidence": evidence, "evidence_kind": "row",
                 "docId": doc_id, "raw": raw}
            triples.append(t)

        # ① 属性值：主体 --rel--> 值
        # 谓词按列给，不用一个笼统的词盖住所有列——email 和 position 不是同一个谓词，
        # 挤成「状态为」会让归并那步的频次统计失真（950 次「状态为」里一半是邮箱）。
        for col, rel in mp.value_cols:
            v = norm(row.get(col))
            if v is None:
                continue
            emit(rel, v, "参数值", node_key("参数值", f"{key}.{col}"))
            triples[-1]["attr"] = col          # 记住它来自哪一列，查的时候好回溯
            triples[-1]["value_is_date"] = is_date(v)

        # ② 指向别的实体的边（外键）
        for e in mp.edges:
            v = norm(row.get(e.from_col))
            if v is None:
                continue
            if e.as_value:
                emit(e.rel_zh, v, e.target_class)
            else:
                # 有编码就用编码当 id——那是跨源对齐的真正锚点
                emit(e.rel_zh, v, e.target_class, node_key(e.target_class, v))

        # ③ 归属：谁负责这件事
        if mp.owner_col:
            v = norm(row.get(mp.owner_col))
            if v:
                emit("负责", v, "人员", node_key("人员", v))

    return triples, warns


def check_coverage(mp: Mapping, sh: Sheet) -> list[str]:
    """哪些列一条规则都没用上——没覆盖就报出来，别静默丢。"""
    used = {mp.id_col, mp.name_col, mp.owner_col, *mp.id_cols, *mp.ignore_cols}
    used |= {c for c, _ in mp.value_cols}
    used |= {e.from_col for e in mp.edges}
    used |= {e.target_col for e in mp.edges if e.target_col}
    unused = [h for h in sh.headers if h and h not in used]
    return unused


# ---------------------------------------------------------------- 审计
def audit(triples: list[dict]) -> dict:
    """外键命中率：指向实体的边里，有多少能找到那一头的节点。

    这是 V4 唯一的硬指标。映射器写得再顺，外键落空 36% 就说明
    「客户和他签的合同」这类问题答不出来——图会碎成一片。
    """
    heads = {t["head_id"] for t in triples}
    fk: dict[tuple, int] = {}
    for t in triples:
        if t["tail_type"] == "参数值":
            continue
        k = (t["tail_type"], t["tail_id"])
        fk[k] = fk.get(k, 0) + 1
    by: dict[str, list] = {}
    for (cls, tid), n in fk.items():
        slot = by.setdefault(cls, [0, 0, []])
        if tid in heads:
            slot[0] += 1
        else:
            slot[1] += 1
            if len(slot[2]) < 8:
                slot[2].append(tid)
    return {"fk": fk, "by_class": by, "heads": heads}


# ---------------------------------------------------------------- CLI
def main() -> int:
    ap = argparse.ArgumentParser(description="V4 结构化通道：表格 → 三元组")
    ap.add_argument("--roots", default=r"E:\项目\1\data\v4\raw",
                    help="去哪找数据文件。默认 V4 真数据；参考数据 E:\\raw\\raw 要显式传——"
                         "12-10 用错默认目录，差点把参考数据当成 V4 在跑")
    ap.add_argument("--mapping", action="append", default=[], help="只处理某个映射")
    ap.add_argument("--all", action="store_true", help="处理全部映射")
    ap.add_argument("--check", action="store_true", help="只查配置覆盖，不写文件")
    ap.add_argument("--out", help="输出 jsonl")
    ap.add_argument("--list", action="store_true", help="列出映射和状态")
    ap.add_argument("--audit", action="store_true", help="算外键命中率，不写文件")
    a = ap.parse_args()

    maps = load_mappings()
    if a.list:
        for k, m in maps.items():
            try:
                paths = find_sheets(m, [a.roots])
            except SystemExit as e:
                print(f"  {k:12s} {m.title:14s} ⚠ {e}")
                continue
            for p in paths:
                try:
                    sh = read_sheet(p, m.array_key)
                    print(f"  {k:12s} {m.title:14s} {len(sh):4d} 行  {sh.name}")
                except SystemExit as e:
                    print(f"  {k:12s} {m.title:14s} ⚠ {e}")
        return 0

    keys = a.mapping or (list(maps) if a.all else [])
    if not keys:
        print("没有指定映射。用 --list 看有哪些。")
        return 2

    all_t, all_w, total_rows = [], [], 0
    skipped: list[tuple[str, str]] = []
    for k in keys:
        if k not in maps:
            raise SystemExit(f"没有这个映射：{k}（有：{list(maps)}）")
        mp = maps[k]
        # 单个文件坏掉不能拖死整条管线：记下来，继续下一个。
        # （12-10：以前这里是裸 SystemExit，来一张列名变了的表就全停）
        try:
            paths = find_sheets(mp, [a.roots])
        except SystemExit as e:
            skipped.append((k, str(e)))
            continue
        # 一份映射可能对上多份文件（按月加的表）。每份都映射，一份坏掉不拖累别的。
        for path in paths:
            try:
                sh = read_sheet(path, mp.array_key)
                unused = check_coverage(mp, sh)
                if unused:
                    print(f"[{k}] ⚠ 这些列没被任何规则用上：{unused}")
                t, w = map_sheet(mp, sh, doc_id := f"x:{sh.name}")
            except SystemExit as e:
                skipped.append((k, str(e).replace("\n", " ")))
                continue
            all_t += t
            all_w += w
            total_rows += len(sh)
            print(f"[{k}] {sh.name}: {len(sh)} 行 → {len(t)} 条")

    # 没配映射的表：不报出来就等于静默丢数据。--all 时把「洞」数清。
    holes: list[str] = []
    if a.all:
        patterns = [m.match for m in maps.values() if m.match]
        for dirpath, _d, names in os.walk(a.roots):
            for n in sorted(names):
                ext = os.path.splitext(n)[1].lower()
                if ext not in (".xlsx", ".xlsm", ".csv", ".json"):
                    continue
                if not any(p in n for p in patterns):
                    holes.append(os.path.join(dirpath, n))
    if holes:
        print(f"\n⚠ 有 {len(holes)} 个表文件没有任何映射，会被跳过（数据等于丢了）：")
        for h in holes:
            print(f"    {os.path.basename(h)}")
        print("    补法：python src_v4/draft_mapping.py --file <路径> 出草稿，看一眼再存进 mappings/")
    if skipped:
        missing = [(k, w) for k, w in skipped if "没找到匹配" in w]
        broken = [(k, w) for k, w in skipped if "没找到匹配" not in w]
        if missing:
            print(f"\n· {len(missing)} 条映射在这个目录里没找到对应文件（跳过）："
                  f"{', '.join(k for k, _ in missing)}")
        if broken:
            print(f"\n⚠ {len(broken)} 条映射没跑成（文件在，但配不上，其余照跑）：")
            for k, why in broken:
                print(f"    [{k}] {why}")

    if a.audit:
        r = audit(all_t)
        tot_ok = sum(v[0] for v in r["by_class"].values())
        tot_bad = sum(v[1] for v in r["by_class"].values())
        if tot_ok + tot_bad:
            rate = tot_ok / (tot_ok + tot_bad)
            print("")
            print(f"外键 {tot_ok} 命中 / {tot_bad} 落空 ({rate:.0%})")
        else:
            print("没有外键")
        for cls, (ok, bad, sample) in sorted(r["by_class"].items()):
            print(f"  {cls:6s} 命中 {ok:4d}  落空 {bad:4d}"
                  + (f"   落空样例 {sample[:4]}" if bad else ""))
        # 落空不是错误：部门/团队编码只出现在组织架构图那种文本里，
        # 得等文本通道抽完再按编码 join。这里只报数，不猜名字。
        return 0

    if a.check:
        print(f"\n合计 {total_rows} 行 / {len(all_t)} 条（只检查，没写文件）")
        return 0

    if a.out:
        os.makedirs(os.path.dirname(os.path.abspath(a.out)), exist_ok=True)
        with open(a.out, "w", encoding="utf-8") as f:
            for t in all_t:
                f.write(json.dumps(t, ensure_ascii=False) + "\n")
        print(f"\n写了 {len(all_t)} 条 → {a.out}")
    if all_w:
        print("警告：")
        for w in all_w[:10]:
            print("  ", w)
        if len(all_w) > 10:
            print(f"  …… 还有 {len(all_w) - 10} 条")
    return 0


if __name__ == "__main__":
    sys.exit(main())
