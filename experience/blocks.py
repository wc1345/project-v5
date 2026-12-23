# -*- coding: utf-8 -*-
"""把 Yuxi 的纯文本回答 / 工具结果，整理成 web（体验层）要的 blocks 和 citations。

web 的 AnswerView 只认 ``[[引用]]`` 引用标记，不渲染 Markdown，所以这里：
  * 去掉 Markdown 记号，按空行拆段落，Markdown 表格 → table 块；
  * 从 v5_search / v5_sql / kuzu_query 的返回里整理 citations（右侧「来源」栏）；
  * 回答没有表格、但最后一条 SQL 是多行结果时，补一个 table 块。
"""
from __future__ import annotations

import json
import re

_MD_EMPH = re.compile(r"\*\*(.+?)\*\*|__(.+?)__")
_MD_LINK = re.compile(r"\[([^\]]+)\]\([^)]+\)")
_TABLE_FROM_RE = re.compile(r"(?is)\b(?:from|join)\s+(?:only\s+)?[\"`]?([A-Za-z_][A-Za-z0-9_]*)[\"`]?")
_CTE_RE = re.compile(r"(?is)(?:with|,)\s*[\"`]?([A-Za-z_][A-Za-z0-9_]*)[\"`]?\s+as\s*\(")


def clean_md(s: str) -> str:
    """摘掉 Markdown 行内记号（加粗、下划线强调、链接、反引号）。"""
    s = _MD_EMPH.sub(lambda m: m.group(1) or m.group(2) or "", s or "")
    s = _MD_LINK.sub(r"\1", s)
    return s.replace("`", "").strip()


def _one_line(s: str, n: int = 140) -> str:
    s = re.sub(r"\s+", " ", clean_md(s)).strip()
    return s if len(s) <= n else s[:n] + "…"


def _table_cells(line: str) -> list[str]:
    return [clean_md(c) for c in line.strip().strip("|").split("|")]


def answer_to_blocks(answer: str) -> list[dict]:
    """纯文本/Markdown 回答 → blocks：段落（拆段、去掉格式外壳）+ 表格块。不改内容。"""
    lines = (answer or "").replace("\r\n", "\n").split("\n")
    blocks: list[dict] = []
    buf: list[str] = []
    list_items: list[str] = []

    def flush_text() -> None:
        if list_items:
            buf.append("；".join(list_items).rstrip("。；; ") + "。")
            list_items.clear()
        if buf:
            text = "\n".join(x for x in buf if x).strip()
            if text:
                blocks.append({"type": "paragraph", "text": text})
            buf.clear()

    i, n = 0, len(lines)
    while i < n:
        s = lines[i].strip()
        if not s:
            flush_text()
            i += 1
            continue
        hm = re.match(r"^#{1,6}\s+(.*)$", s)
        if hm:
            flush_text()
            t = clean_md(hm.group(1)).rstrip("：:")
            if t:
                blocks.append({"type": "paragraph", "text": t})
            i += 1
            continue
        # Markdown 表格：| a | b | 后面紧跟 |---|---|
        if (s.startswith("|") and i + 1 < n
                and re.match(r"^\s*\|?[\s:|-]+\|?\s*$", lines[i + 1]) and "-" in lines[i + 1]):
            flush_text()
            header = _table_cells(s)
            i += 2
            rows = []
            while i < n and lines[i].strip().startswith("|"):
                cells = _table_cells(lines[i])
                cells = (cells + [""] * len(header))[:len(header)]
                rows.append(cells)
                i += 1
            if header:
                blocks.append({"type": "table", "spec": {"columns": header, "rows": rows}})
            continue
        lm = re.match(r"^(?:[-*+]\s+|\d+[.、)]\s+)(.*)$", s)
        if lm:
            item = clean_md(lm.group(1)).rstrip("；;。")
            if item:
                list_items.append(item)
            i += 1
            continue
        if list_items:
            flush_text()
        buf.append(clean_md(s))
        i += 1

    flush_text()
    if not blocks:
        blocks = [{"type": "paragraph", "text": answer or "（没有拿到回答）"}]

    # 与同学版 answer_adapter 对齐：开头的一段作为 headline（前端 h2 大号加粗），
    # 首句之后的内容仍按普通段落渲染。只改第一块，不动其余块。
    if blocks and blocks[0].get("type") == "paragraph":
        text = str(blocks[0].get("text") or "").strip()
        if text:
            head, rest = _split_headline(text)
            blocks[0] = {"type": "headline", "text": head}
            if rest:
                blocks.insert(1, {"type": "paragraph", "text": rest})
    return blocks


def _split_headline(text: str) -> tuple[str, str]:
    """第一段拆成（开头句当 headline，余下当段落）。首句过长时退到第一个分号/整段。"""
    s = (text or "").strip()
    m = re.search(r"[。！？!?]", s)
    if m and m.end() <= 90:
        return s[:m.end()].strip(), s[m.end():].strip()
    m = re.search(r"[；;]", s)
    if m and m.end() <= 90:
        return s[:m.end()].strip(), s[m.end():].strip()
    return s, ""


# ---------------- 工具结果 → citations / 表格 ----------------

def _parse_out(out):
    """Yuxi 的 function_call_output.output 是 [{'type':'input_text','text': '...'}]；
    取出 text 再尝试按 JSON 解析（工具返回的 JSON 字符串）。"""
    if out is None:
        return None
    if isinstance(out, list):
        parts = []
        for p in out:
            if isinstance(p, dict) and isinstance(p.get("text"), str):
                parts.append(p["text"])
            elif isinstance(p, str):
                parts.append(p)
            else:
                parts.append(json.dumps(p, ensure_ascii=False))
        out = "\n".join(parts)
    if isinstance(out, dict):
        return out
    if isinstance(out, str):
        s = out.strip()
        if s[:1] in "[{":
            try:
                return json.loads(s)
            except Exception:  # noqa: BLE001
                return out
        return out
    return out


def _sql_table_name(sql: str) -> str:
    try:
        refs = {m.group(1) for m in _TABLE_FROM_RE.finditer(sql)}
        ctes = {m.group(1) for m in _CTE_RE.finditer(sql)}
        names = sorted(refs - ctes)
        return names[0] if names else ""
    except Exception:  # noqa: BLE001
        return ""


# 结构化工具（同学版）：返回里有 table / chart，可直接做数据可视化
_TABLE_TOOLS = ("ask", "semantic_query", "find_rows", "aggregate", "verify", "link_query",
                "metric_query", "table_query")
_GRAPH_TOOLS = ("ask_kg", "profile", "compare", "assess", "entity_facts")


def _tool_table(out: dict) -> dict | None:
    """结构化工具结果 → {"columns", "rows", "title"}（优先用它自带的 table）。"""
    table = out.get("table") if isinstance(out.get("table"), dict) else None
    if isinstance(table, dict) and table.get("columns"):
        return {
            "columns": list(table.get("columns") or []),
            "rows": list(table.get("rows") or []),
            "title": str(table.get("title") or out.get("title") or out.get("metric") or ""),
        }
    cols = list(out.get("columns") or [])
    rows = out.get("rows") or []
    if isinstance(rows, list) and rows and isinstance(rows[0], dict):
        cols = cols or list(rows[0].keys())
        rows = [[r.get(c) for c in cols] for r in rows]
    if not cols:
        return None
    return {"columns": cols, "rows": list(rows), "title": str(out.get("title") or out.get("metric") or "")}


def _graph_snippet(out: dict) -> str:
    for key in ("facts", "groups", "rows", "cols"):
        items = out.get(key)
        if isinstance(items, list) and items:
            first = items[0]
            if isinstance(first, dict):
                return _one_line(str(first.get("subject") or first.get("rel") or first.get("object") or first), 100)
            return _one_line(str(first), 100)
    return ""


def collect_from_tools(items: list[dict]) -> tuple[list[dict], list[dict]]:
    """从一轮的 items（function_call / function_call_output）里整理 citations 和表格结果。

    返回 (citations, table_results)；table_results 来自成功的 v5_sql 和结构化工具
    （ask / semantic_query / find_rows / aggregate / verify / link_query），每条形如
    {"columns", "rows", "sql"/"chart", "table", "citation_id"}。只认成功返回：错误/空结果不算来源。
    """
    calls: dict[str, tuple[str, dict]] = {}
    for it in items:
        if it.get("type") == "function_call":
            args = it.get("arguments")
            if isinstance(args, str):
                try:
                    args = json.loads(args)
                except Exception:  # noqa: BLE001
                    args = {"_raw": args}
            calls[it.get("call_id")] = (str(it.get("name") or ""), args if isinstance(args, dict) else {})

    citations: list[dict] = []
    seen: set[str] = set()
    table_results: list[dict] = []
    n_sql = n_table = n_graph = 0

    def add(c: dict) -> None:
        cid = str(c.get("id") or "")
        if not cid or cid in seen:
            return
        seen.add(cid)
        citations.append(c)

    for it in items:
        if it.get("type") != "function_call_output":
            continue
        name, args = calls.get(it.get("call_id"), ("", {}))
        out = _parse_out(it.get("output"))
        if name == "v5_search" and isinstance(out, list):
            for h in out[:3]:
                if not isinstance(h, dict) or h.get("error"):
                    continue
                cid = h.get("chunk_id") or h.get("doc_id")
                if not cid:
                    continue
                add({
                    "id": cid,
                    "title": h.get("heading") or h.get("doc_id") or cid,
                    "source": h.get("source_file") or h.get("doc_id") or "",
                    "section": "文档",
                    "snippet": _one_line(h.get("text") or ""),
                    "kind": "document",
                })
        elif name == "v5_sql" and isinstance(out, dict) and "columns" in out:
            cols = list(out.get("columns") or [])
            rows = list(out.get("rows") or [])
            if not cols:
                continue
            n_sql += 1
            table = _sql_table_name(str(args.get("sql") or ""))
            cid = f"sql-{n_sql}"
            add({
                "id": cid,
                "title": (f"{table} 查询结果" if table else "SQL 查询结果"),
                "source": "PostgreSQL v5",
                "section": "表格",
                "rows": out.get("row_count", len(rows)),
                "snippet": "列：" + "、".join(str(c) for c in cols[:8])
                           + (f"；首行：{_one_line(' | '.join(str(v) for v in rows[0]), 100)}" if rows else ""),
                "kind": "table",
            })
            table_results.append({"columns": cols, "rows": rows, "sql": str(args.get("sql") or ""),
                                  "table": table, "citation_id": cid})
        elif name in _TABLE_TOOLS and isinstance(out, dict) and not out.get("error"):
            tbl = _tool_table(out)
            if not tbl or not tbl["columns"]:
                continue
            n_table += 1
            cid = f"{name}-{n_table}"
            cols, rows = tbl["columns"], tbl["rows"]
            title = tbl.get("title") or name
            first_row = ""
            if rows:
                r0 = rows[0] if isinstance(rows[0], (list, tuple)) else list(rows[0].values())
                first_row = f"；首行：{_one_line(' | '.join(str(v) for v in r0), 100)}"
            add({
                "id": cid,
                "title": title,
                "source": str(out.get("source") or "PostgreSQL v5"),
                "section": "表格",
                "rows": len(rows),
                "snippet": "列：" + "、".join(str(c) for c in cols[:8]) + first_row,
                "kind": "table",
            })
            table_results.append({
                "columns": cols, "rows": rows,
                "chart": out.get("chart") if isinstance(out.get("chart"), dict) else None,
                "title": title, "citation_id": cid,
            })
        elif name in _GRAPH_TOOLS and isinstance(out, dict) and not out.get("error"):
            n_graph += 1
            target = out.get("query") or out.get("names") or out.get("name") or ""
            title = {
                "ask_kg": f"图谱：{target}" if target else "图谱查询结果",
                "profile": f"档案：{target}" if target else "实体档案",
                "compare": f"横向对照：{target}" if target else "横向对照",
                "assess": f"维度评估：{target}" if target else "维度评估",
                "entity_facts": f"实体：{target}" if target else "实体事实",
            }.get(name, "图谱查询结果")
            add({
                "id": f"graph-{n_graph}",
                "title": _one_line(title, 80),
                "source": "Kùzu 知识图谱",
                "section": "图谱",
                "rows": out.get("n", 0) if isinstance(out.get("n"), int) else None,
                "snippet": _graph_snippet(out),
                "kind": "graph",
            })
        elif name == "kuzu_query" and isinstance(out, dict) and "columns" in out:
            n_graph += 1
            cypher = _one_line(str(args.get("cypher") or ""), 100)
            add({
                "id": f"graph-{n_graph}",
                "title": "图谱查询结果",
                "source": "Kùzu 知识图谱",
                "section": "图谱",
                "rows": out.get("row_count", len(out.get("rows") or [])),
                "snippet": cypher,
                "kind": "graph",
            })
    return citations, table_results


# ---------------- SQL 结果 → 右侧「数据」工作区的可视化块（chart / table） ----------------

_TOTAL_WORDS = {"合计", "总计", "小计", "全部", "total", "sum"}
_DATE_RE = re.compile(r"^\d{4}[-/年]\d{1,2}(?:[-/月]\d{1,2})?")
_AUX_COL_RE = re.compile(r"^(n|cnt|count|num|rows|months?|min_.*|max_.*|.*_cnt|.*_count|.*_id|id)$", re.I)
_VALUE_COL_RE = re.compile(r"(rev|amount|wan|total|value|sum|gp|profit|score|pct|rate|ratio|fee)", re.I)


def _num(v):
    if isinstance(v, bool) or v is None:
        return None
    if isinstance(v, (int, float)):
        return float(v)
    s = str(v).strip().replace(",", "").replace("，", "")
    if s.endswith("%"):
        s = s[:-1]
    try:
        return float(s)
    except Exception:  # noqa: BLE001
        return None


def _pick_sql_result(sql_results: list[dict]) -> dict | None:
    """一轮里可能查了好几条 SQL（常常最后一条只是核对日期范围、1 行）。
    在所有成功结果里挑最适合出可视化的那条：先看行数×列数，多行多列的优先，
    非「辅助核对」的小结果（1 行）不要。"""
    best, best_score = None, 0
    for r in sql_results or []:
        cols = list(r.get("columns") or [])
        rows = list(r.get("rows") or [])
        n, m = len(rows), len(cols)
        if n < 2 or m < 2 or n > 200:
            continue
        score = n * m
        if score > best_score:
            best, best_score = r, score
    return best


def _chart_from_sql(cols: list, rows: list[list]) -> dict | None:
    """SQL 结果 → ChartSpec（取第一个分类列 + 第一个数值列；时间列走折线，其余柱状）。"""
    if len(rows) < 2 or len(cols) < 2:
        return None
    total_rows = [r for r in rows if str(list(r)[0]).strip().lower() in _TOTAL_WORDS]
    data_rows = [r for r in rows if not (str(list(r)[0]).strip().lower() in _TOTAL_WORDS)] or rows
    if total_rows and len(data_rows) >= 2:
        rows = data_rows
    m = len(cols)
    # 每列的数值比例
    num_frac = []
    for j in range(m):
        vals = [_num(r[j]) if j < len(r) else None for r in rows]
        num_frac.append(sum(1 for v in vals if v is not None) / max(1, len(rows)))
    # 分类列：优先第一列（非数值列）；否则找第一个非数值列
    cat_idx = None
    if num_frac[0] < 0.8:
        cat_idx = 0
    else:
        for j in range(m):
            if num_frac[j] < 0.8:
                cat_idx = j
                break
    if cat_idx is None:
        return None
    # 数值列：跳过 n/count/min_m/max_m/months 这类辅助列；优先名字像金额/比率/得分的，
    # 多个候选时取量级最大的那个（比如 revenue 比 pct 大）；都不像就用第一个数值列
    cand = [j for j in range(m) if j != cat_idx and num_frac[j] >= 0.8]
    if not cand:
        return None
    useful = [j for j in cand if not _AUX_COL_RE.match(str(cols[j]))] or cand
    pref = [j for j in useful if _VALUE_COL_RE.search(str(cols[j]))]
    pool = pref or useful

    def _mag(j):
        vals = [_num(r[j]) for r in rows if j < len(r)]
        vals = [abs(v) for v in vals if v is not None]
        return max(vals) if vals else 0.0

    val_idx = max(pool, key=_mag)
    cats = [str(r[cat_idx]) if cat_idx < len(r) else "" for r in rows]
    data = [_num(r[val_idx]) if val_idx < len(r) else None for r in rows]
    if any(v is None for v in data):
        return None
    is_time = all(_DATE_RE.match(c) for c in cats if c)
    return {
        "type": "line" if is_time else "bar",
        "title": f"{cols[cat_idx]} · {cols[val_idx]}",
        "categories": cats,
        "series": [{"name": str(cols[val_idx]), "data": data}],
    }


def build_visual_blocks(sql_results: list[dict], answer_blocks: list[dict]) -> list[dict]:
    """产出要交给右侧「数据」工作区的可视化块：

    - 从本轮所有成功的表格结果（v5_sql / 结构化工具）里挑最合适的一条 → 能出图就 chart + table，否则只 table；
      结构化工具自带 chart 时直接用它的 chart；
    - 没有表格结果时，保留回答文本里本来就有的 table 块（Markdown 表格转来的）。
    """
    picked = _pick_sql_result(sql_results)
    if picked:
        cols = [str(c) for c in (picked.get("columns") or [])]
        rows = [[("" if v is None else str(v)) for v in list(r)[:len(cols)]] for r in (picked.get("rows") or [])]
        refs = [picked["citation_id"]] if picked.get("citation_id") else []
        out: list[dict] = []
        chart = picked.get("chart") if isinstance(picked.get("chart"), dict) else None
        if not (chart and chart.get("categories") and chart.get("series")):
            chart = _chart_from_sql(cols, picked.get("rows") or [])
        else:
            chart = dict(chart)
        if chart:
            if refs:
                chart["refs"] = refs
            out.append({"type": "chart", "spec": chart})
        spec = {"columns": cols, "rows": rows}
        if picked.get("title"):
            spec["title"] = str(picked["title"])
        if refs:
            spec["refs"] = refs
        out.append({"type": "table", "spec": spec})
        return out
    # 无表格结果：把 answer 里已有的表格（Markdown）当数据块
    return [b for b in answer_blocks if b.get("type") in ("chart", "table")]


def build_scope(answer: str, sql_results: list[dict], citations: list[dict]) -> dict | None:
    """从本轮 SQL 里能推出来的口径标签（period/grain/source）；推不出就不给。"""
    scope: dict = {}
    months = set()
    has_month = has_day = False
    for r in sql_results or []:
        sql = str(r.get("sql") or "")
        for m in re.finditer(r"20\d{2}[-/]\d{1,2}", sql):
            months.add(m.group(0).replace("/", "-"))
        if re.search(r"date_trunc\(\s*'month'|to_char\([^)]*'YYYY-MM'|'YYYY-MM'", sql, re.I):
            has_month = True
        if re.search(r"date_trunc\(\s*'day'|'\d{4}-\d{2}-\d{2}'", sql):
            has_day = True
    if months:
        lo, hi = min(months), max(months)
        scope["period"] = lo if lo == hi else f"{lo} ~ {hi}"
    if has_month:
        scope["grain"] = "月"
    elif has_day:
        scope["grain"] = "日"
    if sql_results:
        scope["source"] = "V5 数据表"
    elif citations:
        scope["source"] = "V5 知识库"
    return scope or None


def classify_status(answer: str, citations: list[dict], unverified: list[str] | None = None) -> str:
    """回答 → 前端 5 态之一（verified / analysis / denied / not_found / clarify）。
    verified 只在「有引用且数字核数通过（unverified 是空列表）」时；unverified=None 表示没核过 → 最多 analysis。
    5 态枚举是前端契约（web/src/types.ts），不新增值。"""
    t = (answer or "").strip()
    if (any(k in t for k in ("无权", "权限不足", "无权限", "权限受限", "受限数据", "被系统拦下"))
            or re.search(r"没有.{0,12}权限", t) or re.search(r"权限.{0,8}(没有开通|未开通|不足)", t)):
        return "denied"
    if any(k in t for k in ("V5 数据里没有", "数据里没有", "查不到", "没有找到", "没有这项数据")):
        return "not_found"
    if t.endswith(("？", "?")) or any(k in t for k in ("需要确认一下", "想确认一下", "是指哪")):
        return "clarify"
    return "verified" if (citations and unverified is not None and not unverified) else "analysis"
