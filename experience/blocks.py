# -*- coding: utf-8 -*-
"""把 Yuxi 的纯文本回答 / 工具结果，整理成 web（体验层）要的 blocks 和 citations。

web 的 AnswerView 只认 ``[[引用]]`` 引用标记，不渲染 Markdown，所以这里：
  * 去掉 Markdown 记号，按空行拆段落，Markdown 表格 → table 块；
  * 从 v5_search / v5_sql / kuzu_query 的返回里整理 citations（右侧「来源」栏）；
  * 回答没有表格、但最后一条 SQL 是多行结果时，补一个 table 块。
"""
from __future__ import annotations

import json
import random
import re

from . import chart_semantics as CS

_MD_EMPH = re.compile(r"\*\*(.+?)\*\*|__(.+?)__")
_MD_LINK = re.compile(r"\[([^\]]+)\]\([^)]+\)")
_TABLE_FROM_RE = re.compile(r"(?is)\b(?:from|join)\s+(?:only\s+)?[\"`]?([A-Za-z_][A-Za-z0-9_]*)[\"`]?")
_CTE_RE = re.compile(r"(?is)(?:with|,)\s*[\"`]?([A-Za-z_][A-Za-z0-9_]*)[\"`]?\s+as\s*\(")


def clean_md(s: str) -> str:
    """摘掉 Markdown 行内记号（加粗、下划线强调、链接、反引号）。"""
    s = _MD_EMPH.sub(lambda m: m.group(1) or m.group(2) or "", s or "")
    s = _MD_LINK.sub(r"\1", s)
    return s.replace("`", "").strip()


def _clean_inline(s: str) -> str:
    """清理单个行内片段，但保留首尾空格，避免拼接时把词粘在一起。"""
    return _MD_LINK.sub(r"\1", s or "").replace("`", "")


def _parse_inline_segments(text: str) -> list[dict]:
    """保留 **加粗** / __加粗__ 为行内 segments；未闭合的标记按普通字符处理。"""
    segments: list[dict] = []
    pos = 0
    raw = text or ""
    for match in _MD_EMPH.finditer(raw):
        before = raw[pos:match.start()]
        if before:
            segments.append({"text": _clean_inline(before)})
        bold_text = (match.group(1) if match.group(1) is not None else match.group(2)) or ""
        bold_text = _clean_inline(bold_text).strip()
        if bold_text:
            segments.append({"text": bold_text, "bold": True})
        pos = match.end()
    tail = raw[pos:]
    if tail:
        segments.append({"text": _clean_inline(tail)})
    merged: list[dict] = []
    for seg in segments:
        text_seg = seg.get("text") or ""
        if not text_seg:
            continue
        is_bold = bool(seg.get("bold"))
        if merged and bool(merged[-1].get("bold")) == is_bold:
            merged[-1]["text"] += text_seg
        else:
            entry = {"text": text_seg}
            if is_bold:
                entry["bold"] = True
            merged.append(entry)
    return merged


def _trim_segments(segments: list[dict]) -> list[dict]:
    out = [dict(seg) for seg in segments if seg.get("text")]
    if not out:
        return []
    out[0]["text"] = out[0]["text"].lstrip()
    out[-1]["text"] = out[-1]["text"].rstrip()
    return [seg for seg in out if seg.get("text")]


def _paragraph_block(text: str) -> dict | None:
    """构造段落块：保留 text 供兼容；有可控加粗时再附 segments。"""
    segments = _trim_segments(_parse_inline_segments(text))
    plain = "".join(seg.get("text") or "" for seg in segments)
    if not plain:
        return None
    block: dict = {"type": "paragraph", "text": plain}
    bold_len = sum(len(seg.get("text") or "") for seg in segments if seg.get("bold"))
    if bold_len and bold_len / max(1, len(plain)) <= 0.5:
        block["segments"] = segments
    return block


def _strip_wrapping_bold(line: str) -> str:
    stripped = line.strip()
    match = re.fullmatch(r"\*\*(.+?)\*\*|__(.+?)__", stripped)
    if not match:
        return ""
    return _clean_inline(match.group(1) if match.group(1) is not None else match.group(2)).strip()


def _one_line(s: str, n: int = 140) -> str:
    s = re.sub(r"\s+", " ", clean_md(s)).strip()
    return s if len(s) <= n else s[:n] + "…"


def _table_cells(line: str) -> list[str]:
    return [clean_md(c) for c in line.strip().strip("|").split("|")]


def answer_to_blocks(answer: str) -> list[dict]:
    """纯文本/Markdown 回答 → blocks：支持简单加粗与小标题，不改原文数字和语义。"""
    lines = (answer or "").replace("\r\n", "\n").split("\n")
    blocks: list[dict] = []
    buf: list[str] = []
    list_items: list[str] = []

    def flush_text() -> None:
        if list_items:
            buf.append("；".join(item.rstrip("。；; ") for item in list_items) + "。")
            list_items.clear()
        if buf:
            text = "\n".join(x for x in buf if x).strip()
            if text:
                block = _paragraph_block(text)
                if block:
                    blocks.append(block)
            buf.clear()

    i, n = 0, len(lines)
    while i < n:
        s = lines[i].strip()
        if not s:
            flush_text()
            i += 1
            continue
        hm = re.match(r"^(#{1,6})\s+(.*)$", s)
        if hm:
            flush_text()
            title = _clean_inline(hm.group(2)).strip().rstrip("：:")
            if title:
                blocks.append({"type": "subheading", "text": title, "level": 2 if len(hm.group(1)) <= 2 else 3})
            i += 1
            continue
        # 独立一行 **短标题**（≤20 字）按小标题渲染；长句仍走行内加粗段落
        if (s.startswith("**") or s.startswith("__")) and (
            s.endswith("**") or s.endswith("__")
        ):
            title = _strip_wrapping_bold(s)
            if title and len(title) <= 20 and "**" not in title and "__" not in title:
                flush_text()
                blocks.append({"type": "subheading", "text": title, "level": 2})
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
            item = _clean_inline(lm.group(1)).strip().rstrip("；;。")
            if item:
                list_items.append(item)
            i += 1
            continue
        if list_items:
            flush_text()
        buf.append(s)
        i += 1

    flush_text()
    if not blocks:
        block = _paragraph_block(answer or "（没有拿到回答）")
        blocks = [block or {"type": "paragraph", "text": answer or "（没有拿到回答）"}]
    return blocks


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
_TABLE_TOOLS = (
    "metric_query", "table_query", "approval_query", "policy_query",
    "ask", "semantic_query", "find_rows", "aggregate", "verify", "link_query",
)
_GRAPH_TOOLS = ("ask_kg", "profile", "compare", "assess", "entity_facts", "real_graph")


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
                "entity_facts": f"实体事实：{target}" if target else "实体事实",
                "compare": f"横向对照：{target}" if target else "横向对照",
                "assess": f"维度评估：{target}" if target else "维度评估",
                "real_graph": f"真实图谱：{target}" if target else "真实图谱",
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
_QUARTER_RE = re.compile(r"^20\d{2}Q[1-4]$", re.I)
_AUX_COL_RE = re.compile(r"^(n|cnt|count|num|rows|months?|min_.*|max_.*|.*_cnt|.*_count|.*_id|id)$", re.I)
_VALUE_COL_RE = re.compile(r"(rev|amount|wan|total|value|sum|gp|profit|score|pct|rate|ratio|fee)", re.I)
_CHART_TYPE_LABELS = {
    "bar": "柱状图",
    "horizontalBar": "条形图",
    "line": "折线图",
    "area": "面积图",
    "donut": "环形图",
    "pie": "饼图",
    "stackedBar": "堆叠柱",
    "groupedBar": "分组柱",
    "scatter": "散点图",
    "radar": "雷达图",
    "heatmap": "热力图",
    "funnel": "漏斗图",
    "gauge": "仪表盘",
}
_SHARE_WORDS = ("占比", "构成", "份额", "比例", "分布", "百分比", "结构", "贡献")
_RANK_WORDS = ("排名", "top", "前", "排序", "最多", "最少", "排行")
_FUNNEL_WORDS = ("漏斗", "转化", "转化率", "阶段转化")
_SCATTER_WORDS = ("散点", "相关性", "关系")
_HEATMAP_WORDS = ("热力", "矩阵", "交叉")
_RADAR_WORDS = ("雷达", "多维", "能力对比")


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
    在所有成功结果里挑最适合出可视化的那条：先看行数×列数；1 行结果保留作仪表盘候选。"""
    best, best_score = None, 0
    for r in sql_results or []:
        cols = list(r.get("columns") or [])
        rows = list(r.get("rows") or [])
        n, m = len(rows), len(cols)
        if n < 1 or m < 1 or n > 200:
            continue
        score = n * m
        if score > best_score:
            best, best_score = r, score
    return best


def _chart_type_options(default_type: str, extra: list[str]) -> list[dict]:
    ordered: list[str] = []
    for item in [default_type, *extra]:
        if item in _CHART_TYPE_LABELS and item not in ordered:
            ordered.append(item)
    return [{"type": item, "label": _CHART_TYPE_LABELS[item]} for item in ordered]


def _finalize_chart_spec(spec: dict) -> dict:
    """在数据形态允许的候选图表里随机选择一个作为本次展示类型。"""
    options = [
        item for item in (spec.get("chartOptions") or [])
        if item.get("type") in _CHART_TYPE_LABELS
    ]
    if options:
        spec["type"] = random.choice(options)["type"]
    return spec


def _is_time_cats(cats: list[str]) -> bool:
    return bool(cats) and all(_DATE_RE.match(c) or _QUARTER_RE.match(c) for c in cats if c)


def _is_long_labels(cats: list[str]) -> bool:
    return bool(cats) and sum(len(c) for c in cats) / max(1, len(cats)) > 6



_TARGET_COL_RE = re.compile(r"(预算|目标|计划|编制|target|budget|plan|quota|headcount)", re.I)
_ACTUAL_COL_RE = re.compile(r"(实际|执行|完成|在职|active|actual|current|value|amount|total|数|量|额|revenue|收入|成本|cost)", re.I)
_RATE_COL_RE = re.compile(r"(率|rate|ratio|pct|percent|margin|占比|达成|cover)", re.I)
_UNIT_RE = re.compile(r"[（(]([^（）()]{1,10})[）)]\s*$")
_UNIT_HINTS = ("人", "万元", "元", "个", "家", "份", "次", "条", "%", "天", "小时", "GB", "卡", "台", "万", "亿")


def _split_label_unit(label: str) -> tuple[str, str]:
    text = str(label or "").strip()
    m = _UNIT_RE.search(text)
    if m:
        unit = m.group(1).strip()
        clean = text[:m.start()].strip()
        if clean and (unit in _UNIT_HINTS or len(unit) <= 4):
            return clean, unit
    return text, ""


def _fmt_metric_number(value: float) -> str:
    if value is None:
        return "—"
    if abs(value - round(value)) < 1e-6:
        return f"{int(round(value)):,}"
    if abs(value) >= 100:
        return f"{value:,.1f}"
    return f"{value:,.2f}".rstrip("0").rstrip(".")


def _row_target_columns(cols: list, row: list) -> tuple[int | None, int | None]:
    """单行结果里识别目标列与数值列；返回 (target_idx, value_idx)。"""
    nums: list[tuple[int, float]] = []
    for idx, cell in enumerate(row):
        val = _num(cell)
        if val is not None:
            nums.append((idx, val))
    if not nums:
        return None, None
    target_idx = None
    if len(nums) > 1:
        for idx, _val in nums:
            label = str(cols[idx]) if idx < len(cols) else ""
            if _TARGET_COL_RE.search(label) and not _RATE_COL_RE.search(label):
                target_idx = idx
                break
    value_candidates = [i for i, _v in nums if i != target_idx]
    if not value_candidates:
        return None, None
    actual = [
        i for i in value_candidates
        if _ACTUAL_COL_RE.search(str(cols[i])) and not _RATE_COL_RE.search(str(cols[i]))
    ]
    non_rate = [i for i in value_candidates if not _RATE_COL_RE.search(str(cols[i]))]
    pool = actual or non_rate or value_candidates
    value_idx = max(pool, key=lambda i: abs(_num(row[i]) or 0))
    if target_idx is not None and value_idx == target_idx:
        target_idx = None
    return target_idx, value_idx


def _stamp_semantics(details, rec, metric) -> None:
    if details is None:
        return
    details["semantics"] = {
        "kind": rec.get("kind") or "",
        "reason": rec.get("reason") or "",
        "metric": (metric or {}).get("name") or "",
        "metricCode": (metric or {}).get("code") or "",
    }


def _single_row_visual(cols, raw_row, title, question, answer, sql, details):
    """单行结果：指标卡 + 图表规格 + 语义说明。"""
    row = list(raw_row or [])[: len(cols)]
    if not row:
        return None
    values = [_num(v) for v in row]
    target_idx, value_idx = _row_target_columns(cols, row)
    if value_idx is None or values[value_idx] is None:
        return None
    labels = [str(c) for c in cols]
    semantic_text = "\n".join([title or "", question or "", answer or "", sql or "", *labels])
    metric = CS.match_metric(semantic_text)
    flags = CS.infer_flags(semantic_text)
    value = float(values[value_idx])
    target = float(values[target_idx]) if target_idx is not None and values[target_idx] is not None else None
    if target is not None and target <= 0:
        target = None
    rate_value = bool(flags.get("rate")) or bool(_RATE_COL_RE.search(labels[value_idx]))
    shape = {
        "single_row": True,
        "has_target": target is not None,
        "rate_value": rate_value,
    }
    rec = CS.recommend(shape, flags, metric)
    options = _chart_type_options(rec["default"], rec["options"][1:])
    value_label, value_unit = _split_label_unit(labels[value_idx])
    title_label = (title or "").strip()
    metric_label = value_label or title_label or ((metric or {}).get("name") or "")
    items: list[dict] = []
    if metric_label:
        item_unit = value_unit
        if not item_unit and "率" in labels[value_idx]:
            item_unit = "%"
        metric_item: dict = {
            "label": metric_label,
            "value": _fmt_metric_number(value),
        }
        if item_unit:
            metric_item["unit"] = item_unit
        first_cell = str(row[0]) if row else ""
        if first_cell and _num(row[0]) is None and (
            _DATE_RE.match(first_cell) or _QUARTER_RE.match(first_cell)
            or re.match(r"^20\d{2}$", first_cell)
        ):
            metric_item["period"] = first_cell
        if target is not None and target_idx is not None:
            target_label, target_unit = _split_label_unit(labels[target_idx])
            target_text = f"{target_label or '目标'} {_fmt_metric_number(target)}"
            if target_unit:
                target_text += f" {target_unit}"
            metric_item["target"] = target_text
            if target > 0:
                ratio = round((value / target) * 100.0, 1)
                metric_item["progress"] = ratio
                metric_item["delta"] = f"执行率 {_fmt_metric_number(ratio)}%"
                metric_item["trend"] = "up" if ratio >= 100 else "flat"
        elif rate_value and 0 <= value <= 100:
            metric_item["progress"] = round(value, 1)
        items.append(metric_item)
    if details is not None:
        details["metric_block"] = (
            {"type": "metrics", "items": items} if items else None
        )
    first_cell = str(row[0]) if row else ""
    category = first_cell if first_cell and _num(row[0]) is None else value_label
    spec: dict = {
        "type": rec["default"],
        "title": title_label or ((metric or {}).get("name") or "") or value_label,
        "categories": [category],
        "series": [{"name": value_label or "数值", "data": [value]}],
        "chartOptions": options,
    }
    if rec["default"] == "gauge" or "gauge" in rec["options"]:
        gauge: dict = {"value": value, "name": value_label or "数值"}
        if target is not None and target > 0:
            gauge["max"] = max(target, value)
        elif rate_value:
            gauge["max"] = 100.0 if value <= 100 else max(value * 1.2, 1.0)
        spec["gauge"] = gauge
    _stamp_semantics(details, rec, metric)
    return spec


def _chart_from_sql(
    cols: list, rows: list[list], title: str = "", question: str = "",
    answer: str = "", sql: str = "", details: dict | None = None,
) -> dict | None:
    """按数据形态与 V5 业务语义推荐适配的 ChartSpec，并给出可切换的适配类型。"""
    if not rows or len(cols) < 1 or len(cols) > 4:
        return None
    m = len(cols)
    clean: list[list] = []
    for row in rows:
        values = list(row)[:m]
        values += [None] * (m - len(values))
        clean.append(values)
    rows = clean
    total_rows = [r for r in rows if str(r[0]).strip().lower() in _TOTAL_WORDS]
    data_rows = [r for r in rows if str(r[0]).strip().lower() not in _TOTAL_WORDS] or rows
    if total_rows and len(data_rows) >= 2:
        rows = data_rows
    semantic_text = "\n".join(
        [title or "", question or "", answer or "", sql or "", *[str(c) for c in cols]]
    )
    metric = CS.match_metric(semantic_text)
    flags = CS.infer_flags(semantic_text)
    share_context = bool(flags.get("share"))
    rank_context = bool(flags.get("rank"))
    funnel_context = bool(flags.get("funnel"))
    scatter_context = bool(flags.get("scatter"))
    heatmap_context = bool(flags.get("heatmap"))
    radar_context = bool(flags.get("radar"))

    num_frac: list[float] = []
    for j in range(m):
        vals = [_num(r[j]) for r in rows]
        num_frac.append(sum(1 for v in vals if v is not None) / max(1, len(rows)))
    cat_cols = [j for j in range(m) if num_frac[j] < 0.8]
    num_cols = [j for j in range(m) if num_frac[j] >= 0.8]
    useful = [j for j in num_cols if not _AUX_COL_RE.match(str(cols[j]))] or num_cols

    def col_mag(j: int) -> float:
        vals = [abs(_num(r[j])) for r in rows if _num(r[j]) is not None]
        return max(vals) if vals else 0.0

    if len(rows) == 1:
        single_spec = _single_row_visual(
            cols, rows[0], title, question, answer, sql, details
        )
        if single_spec:
            return _finalize_chart_spec(single_spec)
        return None

    if not cat_cols:
        if len(useful) < 2:
            return None
        x_idx, y_idx = useful[0], useful[1]
        points = []
        for r in rows:
            x, y = _num(r[x_idx]), _num(r[y_idx])
            if x is not None and y is not None:
                points.append({"name": str(r[0]), "x": x, "y": y})
        if len(points) < 2:
            return None
        name = f"{cols[y_idx]} / {cols[x_idx]}"
        return _finalize_chart_spec({
            "type": "scatter",
            "title": title or name,
            "categories": [point["name"] for point in points],
            "series": [{"name": name, "data": [point["y"] for point in points]}],
            "points": points,
            "chartOptions": _chart_type_options("scatter", ["bar"]),
        })

    # 两个分类列 + 一个数值列：尝试透视成“分类 × 系列”的矩阵
    if len(cat_cols) >= 2 and useful:
        c0, c1 = cat_cols[0], cat_cols[1]
        c0_vals, c1_vals = [], []
        for r in rows:
            v0, v1 = str(r[c0]), str(r[c1])
            if v0 not in c0_vals:
                c0_vals.append(v0)
            if v1 not in c1_vals:
                c1_vals.append(v1)
        if 2 <= len(c0_vals) <= 40 and 2 <= len(c1_vals) <= 6 and len(rows) >= len(c0_vals) + 1:
            val_idx = max(useful, key=col_mag)
            lookup: dict[tuple[str, str], float] = {}
            for r in rows:
                value = _num(r[val_idx])
                if value is None:
                    continue
                key = (str(r[c0]), str(r[c1]))
                lookup[key] = lookup.get(key, 0.0) + value
            if lookup:
                cats = c0_vals
                series = [
                    {
                        "name": c1_name,
                        "data": [round(lookup.get((cat, c1_name), 0.0), 6) for cat in cats],
                    }
                    for c1_name in c1_vals
                ]
                hm_data = []
                for xi, cat in enumerate(cats):
                    for yi, c1_name in enumerate(c1_vals):
                        if (cat, c1_name) in lookup:
                            hm_data.append([xi, yi, round(lookup[(cat, c1_name)], 6)])
                all_values = [v for s in series for v in s["data"]]
                all_nonneg = all(v >= 0 for v in all_values)
                is_time = _is_time_cats(cats)
                share_like = share_context and all_nonneg and len(cats) <= 8
                radar_ok = 3 <= len(cats) <= 8 and 2 <= len(series) <= 4 and all_nonneg
                matrix_shape = {
                    "single_row": False,
                    "multi_series": True,
                    "is_time": is_time,
                    "share": share_context,
                    "rank": rank_context,
                    "donut_ok": False,
                    "funnel_ok": share_like,
                    "radar_ok": radar_ok,
                    "scatter_ok": False,
                    "heatmap_ok": bool(hm_data),
                    "long_labels": _is_long_labels(cats),
                }
                rec = CS.recommend(matrix_shape, flags, metric)
                default = rec["default"]
                extra = rec["options"][1:]
                spec = {
                    "type": default,
                    "title": title or f"{cols[c0]} · {cols[val_idx]}",
                    "categories": cats,
                    "series": series,
                    "heatmap": {"x": c0_vals, "y": c1_vals, "data": hm_data},
                    "chartOptions": _chart_type_options(default, extra),
                }
                if share_like:
                    spec["items"] = [
                        {"name": cat, "value": round(v, 6)}
                        for cat, v in zip(cats, series[0]["data"])
                    ]
                _stamp_semantics(details, rec, metric)
                return _finalize_chart_spec(spec)

    cat_idx = cat_cols[0]
    numeric = [j for j in useful if j != cat_idx]
    if not numeric:
        numeric = [j for j in num_cols if j != cat_idx]
    if not numeric:
        return None
    pref = [j for j in numeric if _VALUE_COL_RE.search(str(cols[j]))]
    ordered_nums = sorted(pref, key=col_mag, reverse=True) + [
        j for j in sorted(numeric, key=col_mag, reverse=True) if j not in pref
    ]
    chosen = ordered_nums[:3]
    cats = [str(r[cat_idx]) for r in rows]
    series = []
    for j in chosen:
        data = [_num(r[j]) for r in rows]
        if any(v is None for v in data):
            continue
        series.append({"name": str(cols[j]), "data": [float(v) for v in data]})
    if not series:
        return None
    all_values = [v for s in series for v in s["data"]]
    all_nonneg = all(v >= 0 for v in all_values)
    is_time = _is_time_cats(cats)
    single = len(series) == 1
    first_data = series[0]["data"]
    total_first = sum(first_data)
    donut_ok = (
        single
        and 2 <= len(cats) <= (12 if share_context else 8)
        and all_nonneg
        and total_first > 0
    )
    funnel_ok = donut_ok
    radar_ok = 3 <= len(cats) <= 8 and 2 <= len(series) <= 4 and all_nonneg
    scatter_ok = len(numeric) >= 2 and len(cats) >= 4 and not is_time
    points = []
    if scatter_ok:
        x_idx, y_idx = numeric[0], numeric[1]
        for cat, r in zip(cats, rows):
            x, y = _num(r[x_idx]), _num(r[y_idx])
            if x is not None and y is not None:
                points.append({"name": cat, "x": x, "y": y})
        scatter_ok = len(points) >= 4

    multi_shape = {
        "single_row": False,
        "multi_series": not single,
        "is_time": is_time,
        "share": share_context,
        "rank": rank_context,
        "donut_ok": donut_ok,
        "funnel_ok": funnel_ok,
        "radar_ok": radar_ok,
        "scatter_ok": scatter_ok,
        "heatmap_ok": False,
        "long_labels": _is_long_labels(cats),
    }
    rec = CS.recommend(multi_shape, flags, metric)
    default = rec["default"]
    extra = rec["options"][1:]
    if scatter_context and scatter_ok and "scatter" not in [default, *extra]:
        extra.append("scatter")
    _stamp_semantics(details, rec, metric)

    spec: dict = {
        "type": default,
        "title": title or f"{cols[cat_idx]} · {series[0]['name']}",
        "categories": cats,
        "series": series,
        "chartOptions": _chart_type_options(default, extra),
    }
    if single and donut_ok:
        spec["items"] = [
            {"name": cat, "value": round(float(v), 6)} for cat, v in zip(cats, first_data)
        ]
    if scatter_ok:
        spec["points"] = points
    return _finalize_chart_spec(spec)


def _result_relevance(rows: list[list[str]], hint: str) -> int:
    """统计结果里有多少个不同单元格文本在问题/回答中出现过，用来判断这条数据是否贴合回答。"""
    if not hint:
        return 0
    seen: set[str] = set()
    hits = 0
    for row in rows[:80]:
        for value in row:
            text = str(value).strip()
            if len(text) < 2 or text in seen:
                continue
            seen.add(text)
            if text in hint:
                hits += 1
    return hits


def _diversify_chart_types(blocks: list[dict]) -> None:
    """多张图表时尽量让图表类型错开，提升同一回答内的展示多样性。"""
    used: set[str] = set()
    for index, block in enumerate(blocks):
        spec = block.get("spec") or {}
        options = [
            o for o in (spec.get("chartOptions") or [])
            if isinstance(o, dict) and o.get("type") in _CHART_TYPE_LABELS
        ]
        if index == 0:
            used.add(str(spec.get("type") or ""))
            continue
        pool = [o for o in options if o.get("type") not in used] or options
        if pool:
            spec["type"] = random.choice(pool)["type"]
        used.add(str(spec.get("type") or ""))


def _chart_visual_block(r: dict, chart: dict) -> dict:
    spec = dict(chart)
    if not spec.get("title") and r.get("title"):
        spec["title"] = str(r["title"])
    if not spec.get("unit") and r.get("unit"):
        spec["unit"] = str(r["unit"])
    if r.get("citation_id"):
        spec["refs"] = [r["citation_id"]]
    return {"type": "chart", "spec": spec}


def _table_visual_block(r: dict, cols: list[str], rows: list[list[str]]) -> dict:
    spec: dict = {"columns": cols, "rows": rows}
    if r.get("title"):
        spec["title"] = str(r["title"])
    if r.get("citation_id"):
        spec["refs"] = [r["citation_id"]]
    return {"type": "table", "spec": spec}



def _progress_block_from_sql(r: dict, cols: list[str], raw_rows: list, title: str = "", question: str = "") -> dict | None:
    """预算/实际/执行率类多行结果 → 进度块（预算、实际、执行率、偏差由前端按数值展示）。"""
    if not raw_rows or len(raw_rows) < 2 or len(raw_rows) > 12:
        return None
    labels = [str(c) for c in cols]
    numeric_cols: list[int] = []
    for j in range(len(labels)):
        vals = [_num(row[j]) if j < len(row) else None for row in raw_rows]
        if sum(1 for v in vals if v is not None) / max(1, len(raw_rows)) >= 0.8:
            numeric_cols.append(j)
    if len(numeric_cols) < 2:
        return None
    budget_idx = next(
        (j for j in numeric_cols
         if re.search(r"(预算|budget|计划|目标|plan|target)", labels[j], re.I)
         and not _RATE_COL_RE.search(labels[j])),
        None,
    )
    if budget_idx is None:
        return None
    actual_idx = next(
        (j for j in numeric_cols
         if j != budget_idx and _ACTUAL_COL_RE.search(labels[j])
         and not _RATE_COL_RE.search(labels[j])),
        None,
    )
    if actual_idx is None:
        others = [j for j in numeric_cols if j != budget_idx and not _RATE_COL_RE.search(labels[j])]
        if not others:
            return None
        actual_idx = others[0]
    rate_idx = next(
        (j for j in numeric_cols
         if j not in (budget_idx, actual_idx) and _RATE_COL_RE.search(labels[j])),
        None,
    )
    label_idx = next(
        (j for j in range(len(labels)) if j not in (budget_idx, actual_idx, rate_idx)),
        None,
    )
    _b_label, unit = _split_label_unit(labels[budget_idx])
    items: list[dict] = []
    for idx, row in enumerate(raw_rows):
        budget = _num(row[budget_idx]) if budget_idx < len(row) else None
        actual = _num(row[actual_idx]) if actual_idx < len(row) else None
        if budget is None or actual is None or budget <= 0:
            continue
        rate = None
        if rate_idx is not None and rate_idx < len(row):
            raw_rate = _num(row[rate_idx])
            if raw_rate is not None:
                rate = raw_rate * 100.0 if raw_rate <= 1.5 else raw_rate
        if rate is None:
            rate = (actual / budget) * 100.0
        label = str(row[label_idx]).strip() if label_idx is not None and label_idx < len(row) else ""
        items.append({
            "label": label or f"第 {idx + 1} 项",
            "budget": round(float(budget), 4),
            "actual": round(float(actual), 4),
            "rate": round(float(rate), 1),
        })
    if not items:
        return None
    combined = f"{question or ''}\n" + "".join(labels)
    default_title = "预算执行" if "预算" in combined else "执行进度"
    block: dict = {
        "type": "progress",
        "title": (title or "").strip() or default_title,
        "items": items,
    }
    if unit:
        block["unit"] = unit
    if r.get("citation_id"):
        block["refs"] = [str(r["citation_id"])]
    return block


_FOLLOWUPS_BY_CODE = {
    "AD_HEAD": ["各部门在职人数对比", "最近几个月的在职人数变化", "在职员工的职级分布"],
    "BIZ_BUDGET": ["哪些部门预算执行率偏低", "预算和实际支出的偏差", "按季度看预算执行趋势"],
    "AD_BUDGET": ["哪些部门预算执行率偏低", "预算和实际支出的偏差", "各部门薪酬成本对比"],
    "AD_PAYROLL": ["薪酬总额按月变化", "各部门薪酬成本对比", "人均薪酬趋势"],
    "BIZ_GM": ["毛利率和净利率对比", "成本结构占比", "各业务线毛利贡献"],
    "BIZ_NET": ["毛利率和净利率对比", "成本结构占比", "净利润按月变化"],
    "BIZ_REV_M": ["各产品线营收占比", "月度营收趋势", "Top 5 客户营收"],
    "BIZ_CASH": ["回款率按月变化", "逾期金额按客户排名", "开票覆盖率趋势"],
    "BIZ_BILL_COVER": ["开票覆盖率趋势", "回款率按月变化", "逾期金额按客户排名"],
    "BIZ_OVERDUE": ["回款率按月变化", "逾期金额按客户排名", "开票覆盖率趋势"],
    "BIZ_TOP5": ["Top 5 客户合同金额", "客户行业分布", "这些客户的回款情况"],
    "BIZ_HEAD_EFF": ["各部门在职人数对比", "月度营收趋势", "人均薪酬趋势"],
    "BIZ_PROJ": ["项目状态分布", "哪些项目存在延期风险？", "项目验收节点情况"],
}

_FOLLOWUP_RULES: list[tuple[tuple[str, ...], list[str]]] = [
    (("在职", "编制", "员工", "离职", "招聘"), ["各部门在职人数对比", "最近几个月的在职人数变化", "在职员工的职级分布"]),
    (("预算", "执行率", "达成率"), ["哪些部门预算执行率偏低", "预算和实际支出的偏差", "按季度看预算执行趋势"]),
    (("毛利", "净利"), ["毛利率和净利率对比", "成本结构占比", "各业务线毛利贡献"]),
    (("营收", "收入", "产品线"), ["各产品线营收占比", "月度营收趋势", "Top 5 客户营收"]),
    (("回款", "开票", "逾期"), ["回款率按月变化", "逾期金额按客户排名", "开票覆盖率趋势"]),
    (("调用", "token", "错误率", "api"), ["API 调用量趋势", "各模型错误率对比", "Token 消耗 Top 租户"]),
    (("gpu", "算力", "利用率", "掉卡", "集群"), ["各集群 GPU 利用率", "GPU 成本与收入对比", "硬件故障次数趋势"]),
    (("客户", "合同", "订单"), ["Top 5 客户合同金额", "合同状态分布", "客户行业分布"]),
    (("薪酬", "人均", "成本"), ["薪酬总额按月变化", "各部门薪酬成本对比", "人均薪酬趋势"]),
    (("sop", "流程", "制度", "要求"), ["这个流程有哪些关键节点？", "相关制度条款在哪里？", "谁负责这个流程？"]),
]


def build_follow_ups(question: str, answer: str = "", status: str = "", semantics: dict | None = None) -> list[str]:
    """按问题命中的 V5 指标/业务域给出可点击的继续追问（只生成问题，不添加事实）。"""
    if status in ("denied", "not_found", "clarify"):
        return []
    metric = CS.match_metric(question or "", answer or "")
    code = str((metric or {}).get("code") or "")
    pool = list(_FOLLOWUPS_BY_CODE.get(code) or [])
    if not pool:
        low = f"{question or ''}\n{answer or ''}".lower()
        for words, items in _FOLLOWUP_RULES:
            if any(word in low for word in words):
                pool = list(items)
                break
    if not pool:
        pool = ["按部门拆分看看", "按时间趋势看看"]
    current = (question or "").strip()
    out: list[str] = []
    for item in pool:
        if item and item != current and item not in out:
            out.append(item)
        if len(out) >= 3:
            break
    return out


def prepare_visual_options(
    sql_results: list[dict], answer_blocks: list[dict], question: str = "", answer: str = ""
) -> dict:
    """准备本次回答的可视化候选：最多 2 个组件。
    - 有多个适合出图的结果 → 最多输出 2 张图表（类型尽量错开）；
    - 只有 1 个适合出图的结果 → 输出 1 个图表 + 1 张最贴合回答的数据表；
    - 都不适合出图 → 只输出 1 张最贴合回答的数据表。
    返回 {charts, chart, table, chosen}，chart 为主图表（兼容 UI 配方）。
    """
    pool: list[tuple[dict, list[str], list[list[str]], list]] = []
    seen: set[str] = set()
    for r in sql_results or []:
        cols = [str(c) for c in (r.get("columns") or [])]
        raw_rows = list(r.get("rows") or [])
        if not cols or not raw_rows or len(raw_rows) > 200:
            continue
        rows = [[("" if v is None else str(v)) for v in list(row)[:len(cols)]] for row in raw_rows]
        sig = json.dumps([cols, rows], ensure_ascii=False, sort_keys=True, default=str)
        if sig in seen:
            continue
        seen.add(sig)
        pool.append((r, cols, rows, raw_rows))
    if pool:
        hint = f"{question}\n{answer}"
        entries: list[dict] = []
        for index, item in enumerate(pool):
            r, cols, rows, raw_rows = item
            details: dict = {}
            chart = _chart_from_sql(
                cols, raw_rows, title=str(r.get("title") or ""), question=question,
                answer=answer, sql=str(r.get("sql") or ""), details=details,
            )
            if not chart:
                existing = r.get("chart") if isinstance(r.get("chart"), dict) else None
                if existing and existing.get("categories") and existing.get("series"):
                    chart = dict(existing)
            progress_block = _progress_block_from_sql(
                r, cols, raw_rows, title=str(r.get("title") or ""), question=question,
            )
            entries.append({
                "index": index,
                "item": item,
                "relevance": _result_relevance(rows, hint),
                "area": len(rows) * len(cols),
                "chart": chart,
                "semantics": details.get("semantics"),
                "metric_block": details.get("metric_block"),
                "progress": progress_block,
            })

        def rank_key(entry: dict) -> tuple:
            return (entry["relevance"], entry["area"], -entry["index"])

        chartable = sorted([e for e in entries if e["chart"]], key=rank_key, reverse=True)
        table_ranked = sorted(entries, key=rank_key, reverse=True)
        chart_entries: list[dict] = []
        table_entry: dict | None = None
        if chartable:
            primary = chartable[0]
            chart_entries.append(primary)
            second = chartable[1] if len(chartable) > 1 else None
            best_table = table_ranked[0]
            if second and (best_table is primary or best_table["relevance"] <= second["relevance"]):
                chart_entries.append(second)
            else:
                if best_table is primary or best_table["relevance"] <= primary["relevance"]:
                    table_entry = primary
                else:
                    table_entry = best_table
        elif table_ranked:
            table_entry = table_ranked[0]

        chart_blocks = [
            _chart_visual_block(entry["item"][0], entry["chart"]) for entry in chart_entries
        ]
        if len(chart_blocks) > 1:
            _diversify_chart_types(chart_blocks)
        table_block = None
        if table_entry:
            r, cols, rows, _raw = table_entry["item"]
            table_block = _table_visual_block(r, cols, rows)
        primary_chart = chart_blocks[0] if chart_blocks else None
        visual_entries = chart_entries + ([table_entry] if table_entry else [])
        primary_semantics = next(
            (e.get("semantics") for e in visual_entries if e.get("semantics")), None
        )
        primary_metric = next(
            (e.get("metric_block") for e in visual_entries if e.get("metric_block")), None
        )
        primary_progress = next(
            (e.get("progress") for e in table_ranked if e.get("progress")), None
        )
        return {
            "charts": chart_blocks,
            "chart": primary_chart,
            "table": table_block,
            "chosen": "chart" if primary_chart else ("table" if table_block else None),
            "metric": primary_metric,
            "progress": primary_progress,
            "semantics": primary_semantics,
        }
    for block in answer_blocks or []:
        if block.get("type") in ("chart", "table"):
            btype = block.get("type")
            chart_block = block if btype == "chart" else None
            table_block = block if btype == "table" else None
            return {
                "charts": [chart_block] if chart_block else [],
                "chart": chart_block,
                "table": table_block,
                "chosen": btype,
                "metric": None,
                "progress": None,
                "semantics": None,
            }
    return {"charts": [], "chart": None, "table": None, "chosen": None,
            "metric": None, "progress": None, "semantics": None}


def build_visual_blocks(
    sql_results: list[dict], answer_blocks: list[dict], question: str = "", answer: str = ""
) -> list[dict]:
    """兼容旧调用：产出图表和明细表（最多 2 个组件）。"""
    options = prepare_visual_options(sql_results, answer_blocks, question=question, answer=answer)
    out: list[dict] = list(options.get("charts") or [])
    if options.get("table"):
        out.append(options["table"])
    return out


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
    metric = CS.match_metric(answer or "", "".join(str(r.get("sql") or "") for r in sql_results or []))
    if metric:
        name = str(metric.get("name") or "").strip()
        if name:
            scope["metric"] = name
        caveat = str(metric.get("caveat") or "").strip()
        if caveat and len(caveat) <= 80:
            scope["note"] = caveat
    if sql_results:
        scope["source"] = "V5 数据表"
    elif citations:
        scope["source"] = "V5 知识库"
    elif metric:
        scope["source"] = "V5 指标字典"
    return scope or None


def classify_status(answer: str, citations: list[dict], unverified: list[str] | None = None) -> str:
    """回答 → 前端 5 态之一（verified / analysis / denied / not_found / clarify）。"""
    t = (answer or "").strip()
    if (any(k in t for k in ("无权", "权限不足", "无权限", "权限受限", "受限数据", "被系统拦下"))
            or re.search(r"没有.{0,12}权限", t) or re.search(r"权限.{0,8}(没有开通|未开通|不足)", t)):
        return "denied"
    if any(k in t for k in ("V5 数据里没有", "数据里没有", "查不到", "没有找到", "没有这项数据")):
        return "not_found"
    if t.endswith(("？", "?")) or any(k in t for k in ("需要确认一下", "想确认一下", "是指哪")):
        return "clarify"
    return "verified" if citations else "analysis"
