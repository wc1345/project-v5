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


def collect_from_tools(items: list[dict]) -> tuple[list[dict], tuple[list[str], list[list]] | None]:
    """从一轮的 items（function_call / function_call_output）里整理 citations 和最后一条 SQL 表格。

    返回 (citations, last_sql_table)，last_sql_table = (columns, rows) 或 None。
    只认成功返回：错误/空结果不算来源。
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
    last_sql = None
    n_sql = n_graph = 0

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
            add({
                "id": f"sql-{n_sql}",
                "title": (f"{table} 查询结果" if table else "SQL 查询结果"),
                "source": "PostgreSQL v5",
                "section": "表格",
                "rows": out.get("row_count", len(rows)),
                "snippet": "列：" + "、".join(str(c) for c in cols[:8])
                           + (f"；首行：{_one_line(' | '.join(str(v) for v in rows[0]), 100)}" if rows else ""),
                "kind": "table",
            })
            last_sql = (cols, rows)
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
    return citations, last_sql


def add_sql_table(blocks: list[dict], last_sql) -> list[dict]:
    """回答里没有表格、但最后一条 SQL 是多行多列结果时，补一个 table 块。"""
    if not last_sql:
        return blocks
    if any(b.get("type") == "table" for b in blocks):
        return blocks
    cols, rows = last_sql
    if len(cols) < 2 or len(rows) < 2 or len(rows) > 30:
        return blocks
    cells = []
    for r in rows:
        cells.append(["" if v is None else str(v) for v in list(r)[:len(cols)]])
    tbl = {"type": "table", "spec": {"columns": [str(c) for c in cols], "rows": cells}}
    # 有「如下：」这类引导句就插在第一段之后，否则放最后
    pos = 1 if blocks and str(blocks[0].get("text", "")).rstrip().endswith(("：", ":")) else len(blocks)
    return blocks[:pos] + [tbl] + blocks[pos:]
