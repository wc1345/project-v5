"""把 V4 agent 的答案投影成 V5 体验层的 AgentResult。"""
from __future__ import annotations

import ast
import copy
import json
import re
from typing import Any

from .collector import EvidenceCollector


def _text(value: Any) -> str:
    if value is None:
        return ""
    return str(value).strip()


_PAIR_RE = re.compile(r"\[\s*([^,\[\]{}]+?)\s*,\s*[\"“](.+?)[\"”]\s*\]", re.S)


def _norm_evidence(items: Any) -> list[dict[str, str]]:
    """容忍 dict、JSON 字符串，以及模型偶尔回的非标准 [doc, "quote"] 文本。"""
    out: list[dict[str, str]] = []

    def visit(value: Any) -> None:
        if value is None:
            return
        if isinstance(value, dict):
            doc = _text(value.get("文档") or value.get("doc"))
            quote = _text(value.get("原文") or value.get("quote") or value.get("text"))
            if doc or quote:
                out.append({"doc": doc, "quote": quote})
            return
        if isinstance(value, (list, tuple)):
            if (
                len(value) == 2
                and isinstance(value[0], str)
                and isinstance(value[1], str)
                and not str(value[0]).lstrip().startswith(("[", "{"))
            ):
                out.append({"doc": _text(value[0]), "quote": _text(value[1])})
                return
            for item in value:
                visit(item)
            return
        text_value = _text(value)
        if not text_value:
            return
        stripped = text_value.strip()
        if stripped.startswith(("[", "{")):
            parsed = None
            try:
                parsed = json.loads(stripped)
            except Exception:
                try:
                    parsed = ast.literal_eval(stripped)
                except Exception:
                    parsed = None
            if isinstance(parsed, (list, tuple, dict)):
                visit(parsed)
                return
        pairs = _PAIR_RE.findall(stripped)
        if pairs:
            for doc, quote in pairs:
                out.append({"doc": _text(doc), "quote": _text(quote)})
            return
        out.append({"doc": "", "quote": text_value})

    if isinstance(items, (list, tuple)):
        for item in items:
            visit(item)
    else:
        visit(items)
    return out


class _CitationBuilder:
    def __init__(self) -> None:
        self.items: list[dict[str, Any]] = []
        self._by_chunk: dict[str, str] = {}
        self._by_graph: dict[str, str] = {}
        self._doc_text: dict[str, str] = {}
        self._full_text: dict[str, str] = {}
        self._search_hits: list[tuple[str, str, str]] = []
        self._doc_id: dict[str, str] = {}
        self._graph_ids: list[str] = []

    def add_search_hit(self, hit: dict[str, Any]) -> str:
        chunk_id = _text(hit.get("chunk_id")) or (
            _text(hit.get("doc_id")) + "|" + _text(hit.get("text"))[:60]
        )
        if chunk_id in self._by_chunk:
            return self._by_chunk[chunk_id]
        cid = f"c{len(self.items) + 1}"
        doc = _text(hit.get("doc_id") or hit.get("doc"))
        source = _text(hit.get("source_file") or hit.get("doc_type") or "v5_chunks")
        text = _text(hit.get("text"))
        citation: dict[str, Any] = {
            "id": cid,
            "title": doc or "文档片段",
            "source": source,
            "snippet": text[:260],
            "kind": "document",
        }
        if hit.get("section"):
            citation["section"] = _text(hit.get("section"))
        if hit.get("doc_date"):
            citation["effectiveDate"] = _text(hit.get("doc_date"))
        self.items.append(citation)
        self._by_chunk[chunk_id] = cid
        if doc:
            self._doc_text.setdefault(doc, "")
            self._doc_text[doc] += "\n" + text
        self._full_text[cid] = text
        self._doc_id[cid] = doc
        self._search_hits.append((cid, doc, text))
        return cid

    def add_graph(self, result: dict[str, Any]) -> str | None:
        entity = result.get("entity") or {}
        if not entity or result.get("error"):
            return None
        key = _text(entity.get("id"))
        if key in self._by_graph:
            return self._by_graph[key]
        facts = result.get("facts") or []
        snippet = "；".join(
            f"{fact.get('subject')}—{fact.get('rel')}→{fact.get('object')}"
            for fact in facts[:6]
        )[:260]
        cid = f"c{len(self.items) + 1}"
        title = f"图谱 · {entity.get('label_cn') or entity.get('type')} · {entity.get('name')}"
        self.items.append(
            {
                "id": cid,
                "title": title,
                "source": "Kuzu v5",
                "snippet": snippet or "图谱实体",
                "kind": "graph",
            }
        )
        self._by_graph[key] = cid
        self._full_text[cid] = snippet
        self._graph_ids.append(cid)
        return cid

    def add_synthetic(self, doc: str, quote: str) -> str:
        cid = f"c{len(self.items) + 1}"
        self.items.append(
            {
                "id": cid,
                "title": doc or "回答依据",
                "source": "agent 依据",
                "snippet": quote[:260],
                "kind": "document",
            }
        )
        self._full_text[cid] = quote
        return cid

    def add_metric(self, result: dict[str, Any], kind: str = "metric") -> str:
        cid = f"c{len(self.items) + 1}"
        title = _text((result.get("table") or {}).get("title") or result.get("metric"))
        source = _text(result.get("source") or "PG v5")
        snippet = _text(result.get("note"))
        self.items.append(
            {
                "id": cid,
                "title": title or "指标查询",
                "source": source,
                "snippet": snippet[:260],
                "kind": kind,
            }
        )
        self._full_text[cid] = snippet
        return cid

    def match_evidence(self, doc: str, quote: str) -> str | None:
        """只认工具返回里真实出现过的依据，避免把模型编的文档变成引用。"""
        needle = quote.replace("\n", " ").strip()
        doc_norm = doc.replace("\\", "/").strip()

        def doc_matches(cid: str, title: str) -> bool:
            if not doc_norm:
                return True
            candidates = {title, self._doc_id.get(cid, "")}
            for candidate in candidates:
                if not candidate:
                    continue
                if doc_norm == candidate or doc_norm in candidate or candidate in doc_norm:
                    return True
            return False

        for cid, text in self._full_text.items():
            title = next(
                (str(item.get("title") or "") for item in self.items if item["id"] == cid),
                "",
            )
            if not doc_matches(cid, title):
                continue
            if needle:
                short = needle[:50].replace('"', "").strip()
                if short and (short in text or text[:50] in needle):
                    return cid
            elif title:
                return cid
        # 没有提供引文时，才允许只按文档名命中。
        if not needle and doc_norm:
            for item in self.items:
                title = _text(item.get("title"))
                if title and (doc_norm in title or title in doc_norm):
                    return str(item["id"])
        return None


def _status(answer: dict[str, Any], collector: EvidenceCollector, citations: list[dict[str, Any]]) -> str:
    conclusion = _text(answer.get("结论"))
    if collector.has_ambiguous() and not citations:
        return "clarify"
    if collector.has_denied() and not citations:
        return "denied"
    if not citations and (
        not conclusion
        or conclusion in {"（没出结果）", "（空答案）"}
        or "查不到" in conclusion
        or "没找到" in conclusion
        or "没有找到" in conclusion
    ):
        return "not_found"
    if citations and any(
        call.name == "verify"
        and call.result
        and call.ok
        and call.result.get("ok") is True
        for call in collector.calls
    ):
        return "verified"
    return "analysis"


def _clarify_block(
    collector: EvidenceCollector, original_question: str
) -> dict[str, Any] | None:
    """把工具返回的歧义候选整理成前端可点选的 clarify 块。"""
    for call in reversed(collector.calls):
        result = call.result or {}
        if result.get("error") != "ambiguous":
            continue
        candidates = result.get("candidates") or []
        if not candidates:
            continue
        ambiguous_name = _text(
            call.args.get("name")
            or result.get("query")
            or result.get("name")
            or ""
        )
        options: list[dict[str, str]] = []
        seen_ids: set[str] = set()
        for candidate in candidates:
            if not isinstance(candidate, dict):
                continue
            cid = _text(candidate.get("id"))
            cname = _text(candidate.get("name"))
            label_cn = _text(
                candidate.get("label_cn")
                or candidate.get("label")
                or candidate.get("type")
            )
            key = cid or cname
            if not key or key in seen_ids:
                continue
            seen_ids.add(key)
            target = cid or cname
            if ambiguous_name and ambiguous_name in original_question:
                value = original_question.replace(ambiguous_name, target, 1)
            elif original_question:
                value = f"{target} {original_question}".strip()
            else:
                value = target
            label = cname or target
            if label_cn or cid:
                label = f"{label}（{label_cn or '实体'}，{cid or '无编号'}）"
            description = f"{label_cn} · 编号 {cid}" if cid else label_cn
            options.append(
                {
                    "label": label[:90],
                    "value": value[:300],
                    "description": description[:120],
                }
            )
            if len(options) >= 4:
                break
        if not options:
            continue
        question = (
            f"「{ambiguous_name}」可能对应多个对象，请确认你要查哪一个："
            if ambiguous_name
            else "需要确认你指的是哪一个对象："
        )
        return {"type": "clarify", "question": question, "options": options}
    return None


def project(answer: dict[str, Any], collector: EvidenceCollector, request_id: str, mode: str) -> dict[str, Any]:
    """返回与 web/src/api/types.ts 的 AgentResult 对齐的字典。"""
    builder = _CitationBuilder()
    graph: dict[str, Any] | None = None
    metric_visuals: list[tuple[str, dict[str, Any]]] = []
    seen_metrics: set[tuple[str, str, str, str]] = set()

    for call in collector.calls:
        result = call.result
        if not result:
            continue
        if call.name == "search_docs":
            for hit in result.get("hits") or []:
                builder.add_search_hit(hit)
        elif call.name == "ask_kg":
            builder.add_graph(result)
            if result.get("graph") and not result.get("error"):
                graph = result["graph"]
        elif call.name == "ask":
            if not result.get("error") and (
                result.get("rows") or result.get("table") or result.get("chart")
            ):
                table_spec = result.get("table")
                metric_key = (
                    call.name,
                    _text(result.get("intent")),
                    _text((table_spec or {}).get("title") if isinstance(table_spec, dict) else ""),
                    _text(result.get("source")),
                )
                if metric_key not in seen_metrics:
                    seen_metrics.add(metric_key)
                    cid = builder.add_metric(result)
                    metric_visuals.append((cid, result))
        elif call.name == "profile":
            builder.add_graph(result)
            if result.get("graph") and not result.get("error"):
                graph = result["graph"]
        elif call.name in ("compare", "assess", "verify"):
            if not result.get("error") and (
                result.get("rows") or result.get("table") or result.get("chart")
            ):
                table_spec = result.get("table")
                args_key = json.dumps(
                    call.args, ensure_ascii=False, sort_keys=True, default=str
                )
                metric_key = (
                    call.name,
                    args_key,
                    _text((table_spec or {}).get("title") if isinstance(table_spec, dict) else ""),
                    _text(result.get("source")),
                )
                if metric_key not in seen_metrics:
                    seen_metrics.add(metric_key)
                    cid = builder.add_metric(
                        result,
                        kind="metric" if call.name == "verify" else "table",
                    )
                    metric_visuals.append((cid, result))
        elif call.name in ("find_rows", "aggregate", "semantic_query", "link_query"):
            if not result.get("error") and (
                result.get("rows") or result.get("table") or result.get("chart")
            ):
                table_spec = result.get("table")
                args_key = json.dumps(
                    call.args, ensure_ascii=False, sort_keys=True, default=str
                )
                metric_key = (
                    call.name,
                    args_key,
                    _text((table_spec or {}).get("title") if isinstance(table_spec, dict) else ""),
                    _text(result.get("source")),
                )
                if metric_key not in seen_metrics:
                    seen_metrics.add(metric_key)
                    kind = "metric" if call.name == "semantic_query" else "table"
                    cid = builder.add_metric(result, kind=kind)
                    metric_visuals.append((cid, result))

    evidence_items = _norm_evidence(answer.get("依据"))
    evidence_blocks: list[dict[str, Any]] = []
    verified_evidence = 0
    for evidence in evidence_items:
        doc = evidence["doc"]
        quote = evidence["quote"]
        cid = builder.match_evidence(doc, quote)
        if cid is None:
            continue
        verified_evidence += 1
        prefix = f"{doc}：" if doc else ""
        marker = f"[[{cid}]]"
        quote_text = quote.replace("\n", " ").strip()
        evidence_blocks.append(
            {
                "type": "paragraph",
                "text": f"依据：{prefix}{quote_text}{marker}",
            }
        )
    if not evidence_blocks and not metric_visuals:
        # 模型没有给出可核实的引文时，用本次工具真实返回的片段兜底展示证据，
        # 不让“模型自己写的文档名”变成引用。
        if builder._graph_ids:
            for cid in builder._graph_ids[:1]:
                item = next((item for item in builder.items if item["id"] == cid), None)
                if item and item.get("snippet"):
                    evidence_blocks.append(
                        {
                            "type": "paragraph",
                            "text": f"图谱：{item['snippet']}[[{cid}]]",
                        }
                    )
        for cid, doc, text in builder._search_hits[:2]:
            snippet = text.replace("\n", " ").strip()[:220]
            if snippet:
                evidence_blocks.append(
                    {
                        "type": "paragraph",
                        "text": f"依据：{doc}：{snippet}[[{cid}]]",
                    }
                )

    conclusion = _text(answer.get("结论")) or "（没出结果）"
    original_question = _text(answer.get("question"))
    blocks: list[dict[str, Any]] = [{"type": "headline", "text": conclusion}]
    clarify_block = _clarify_block(collector, original_question)
    if clarify_block is not None:
        blocks.append(clarify_block)
    detail = _text(answer.get("说明"))
    if detail:
        parts = [part.strip() for part in re.split(r"\n{1,}", detail) if part.strip()]
        for part in parts[:5]:
            # 去掉模型偶尔加的列表前缀，保持段落整洁
            cleaned = re.sub(r"^(?:[-*•]|\d+[.、)])\s*", "", part).strip()
            if cleaned:
                blocks.append({"type": "paragraph", "text": cleaned})
    lean = _text(answer.get("倾向"))
    if lean:
        blocks.append({"type": "paragraph", "text": f"倾向：{lean}"})
    counter = _text(answer.get("反向"))
    if counter and counter not in {"未见相反材料", "未见相反材料。", "无"}:
        blocks.append({"type": "paragraph", "text": f"反向：{counter}"})
    blocks.extend(evidence_blocks)
    for cid, metric in metric_visuals:
        chart_spec = copy.deepcopy(metric.get("chart"))
        if chart_spec:
            chart_spec["refs"] = [cid]
            blocks.append({"type": "chart", "spec": chart_spec, "refs": [cid]})
        table_spec = copy.deepcopy(metric.get("table"))
        if table_spec:
            table_spec["refs"] = [cid]
            blocks.append({"type": "table", "spec": table_spec, "refs": [cid]})
    missing = _text(answer.get("没有的"))
    if missing:
        blocks.append(
            {
                "type": "caveat",
                "title": "边界与未覆盖",
                "text": missing,
            }
        )

    trace = []
    for call in collector.calls:
        result = call.result or {}
        error = result.get("error")
        rows = result.get("n")
        if rows is None and call.name == "describe":
            rows = result.get("docs_visible_total")
        trace.append(
            {
                "step": call.index,
                "tool": call.name,
                "rows": rows,
                "ms": call.elapsed_ms,
                "ok": bool(call.ok and not error),
                "note": _text(error) if error else "",
            }
        )

    status = _status(answer, collector, builder.items)
    result: dict[str, Any] = {
        "id": request_id,
        "status": status,
        "blocks": blocks,
        "citations": builder.items,
        "debug": {
            "trace": trace,
            "answerSource": "v4-architecture",
            "mode": mode,
            "requestId": request_id,
        },
    }
    if graph:
        result["graph"] = graph
    return result
