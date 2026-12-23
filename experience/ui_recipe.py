# -*- coding: utf-8 -*-
"""轻量 UI 配方选择：让模型在受控组件/图表类型中选择本次展示方案。

只选择“用哪个组件、哪种图表、放在哪里”，不生成任何数字或事实；
模型不可用、超时或返回非法值时，回退到确定性默认配方。
"""
from __future__ import annotations

import copy
import json
import os
import re
import sys
import urllib.error
import urllib.request
from typing import Any

PLACEMENTS = ("workbench", "inline")
POSITIONS = ("after_summary", "end")
LAYOUT_TEMPLATES = ("overview", "comparison", "investigation", "report")


def _llm_config() -> tuple[str, str, str]:
    base = (
        os.environ.get("LLM_BASE")
        or os.environ.get("LLM_BASE_URL")
        or ""
    ).strip().rstrip("/")
    key = (os.environ.get("LLM_API_KEY") or "").strip()
    model = (os.environ.get("LLM_MODEL") or "deepseek-chat").strip()
    return base, key, model


def _extract_json(text: Any) -> dict | None:
    if not isinstance(text, str):
        return None
    raw = text.strip()
    if not raw:
        return None
    raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw, flags=re.I | re.S).strip()
    try:
        obj = json.loads(raw)
        return obj if isinstance(obj, dict) else None
    except Exception:  # noqa: BLE001
        pass
    start, end = raw.find("{"), raw.rfind("}")
    if start >= 0 and end > start:
        try:
            obj = json.loads(raw[start:end + 1])
            return obj if isinstance(obj, dict) else None
        except Exception:  # noqa: BLE001
            return None
    return None


def _post_chat(body: dict, timeout: float) -> dict | None:
    base, key, _model = _llm_config()
    if not base or not key:
        print("[ui_recipe] missing LLM_BASE/LLM_API_KEY", file=sys.stderr, flush=True)
        return None
    req = urllib.request.Request(
        base + "/chat/completions",
        data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Authorization": "Bearer " + key,
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        content = ((data.get("choices") or [{}])[0].get("message") or {}).get("content")
        parsed = _extract_json(content)
        if parsed is None:
            print(
                f"[ui_recipe] invalid content: {str(content)[:300]!r}",
                file=sys.stderr,
                flush=True,
            )
        return parsed
    except urllib.error.HTTPError as exc:
        # 少数 provider 不支持 response_format：去掉后再试一次
        if exc.code in (400, 422) and "response_format" in body:
            fallback = dict(body)
            fallback.pop("response_format", None)
            return _post_chat(fallback, timeout)
        print(f"[ui_recipe] HTTP {exc.code}: {str(exc)[:160]}", file=sys.stderr, flush=True)
        return None
    except Exception as exc:  # noqa: BLE001
        print(
            f"[ui_recipe] model call failed: {type(exc).__name__}: {str(exc)[:160]}",
            file=sys.stderr,
            flush=True,
        )
        return None


def _available_components(visual_options: dict) -> list[str]:
    out: list[str] = []
    for key in ("chart", "table"):
        if visual_options.get(key):
            out.append(key)
    return out


def _normalize(
    raw: dict | None,
    allowed_components: list[str],
    allowed_chart_types: list[str],
    default_component: str,
    default_chart_type: str | None,
    source: str,
    default_template: str = "report",
) -> dict:
    comp = str((raw or {}).get("visual_component") or "").strip().lower()
    if comp not in allowed_components:
        comp = default_component
    chart_type = None
    if comp == "chart":
        candidate = str((raw or {}).get("chart_type") or "").strip()
        chart_type = candidate if candidate in allowed_chart_types else default_chart_type
    placement = str((raw or {}).get("visual_placement") or "").strip().lower()
    if placement not in PLACEMENTS:
        placement = "workbench"
    position = str((raw or {}).get("visual_position") or "").strip().lower()
    if position not in POSITIONS:
        position = "end"
    template = str((raw or {}).get("layout_template") or "").strip().lower()
    if template not in LAYOUT_TEMPLATES:
        template = default_template if default_template in LAYOUT_TEMPLATES else "report"
    return {
        "visualComponent": comp,
        "chartType": chart_type,
        "visualPlacement": placement,
        "visualPosition": position,
        "layoutTemplate": template,
        "source": source,
    }


def fallback_template(
    visual_options: dict,
    status: str = "",
    has_graph: bool = False,
    has_docs: bool = False,
) -> str:
    """按业务语义与结果形态选一个受控布局模板（纯规则，不额外调用模型）。"""
    sem = visual_options.get("semantics") or {}
    kind = str(sem.get("kind") or "")
    charts = visual_options.get("charts") or []
    has_chart = bool(visual_options.get("chart") or charts)
    has_table = bool(visual_options.get("table"))
    has_metric = bool(visual_options.get("metric"))
    if has_graph:
        return "investigation"
    if has_docs and not has_chart and not has_table:
        return "investigation"
    if kind in ("comparison", "target") or len(charts) > 1:
        return "comparison"
    if has_metric or has_chart or has_table:
        return "overview"
    if has_docs:
        return "investigation"
    return "report"


def fallback_recipe(
    visual_options: dict,
    status: str = "",
    has_graph: bool = False,
    has_docs: bool = False,
) -> dict | None:
    """确定性兜底配方：优先图表，放右侧工作区，并按语义/结果选布局模板。"""
    available = _available_components(visual_options)
    if not available:
        return None
    chart_spec = ((visual_options.get("chart") or {}).get("spec") or {})
    allowed_types = [
        str(o.get("type") or "")
        for o in (chart_spec.get("chartOptions") or [])
        if isinstance(o, dict) and o.get("type")
    ]
    default_component = str(visual_options.get("chosen") or available[0])
    if default_component not in available:
        default_component = available[0]
    template = fallback_template(
        visual_options, status=status, has_graph=has_graph, has_docs=has_docs
    )
    return _normalize(
        None,
        available,
        allowed_types,
        default_component,
        str(chart_spec.get("type") or "") or None,
        "fallback",
        default_template=template,
    )


def select_recipe(
    question: str,
    answer: str,
    status: str,
    visual_options: dict,
    timeout: float | None = None,
    has_graph: bool = False,
    has_docs: bool = False,
) -> dict | None:
    """调用轻量模型选择 UI 配方；失败时返回确定性 fallback 配方。"""
    available = _available_components(visual_options)
    if not available:
        return None
    chart_block = visual_options.get("chart") or {}
    chart_spec = chart_block.get("spec") or {}
    chart_options = [
        {"type": str(o.get("type") or ""), "label": str(o.get("label") or o.get("type") or "")}
        for o in (chart_spec.get("chartOptions") or [])
        if isinstance(o, dict) and o.get("type")
    ]
    allowed_types = [o["type"] for o in chart_options]
    default_component = str(visual_options.get("chosen") or available[0])
    if default_component not in available:
        default_component = available[0]
    default_chart_type = str(chart_spec.get("type") or "") or None
    template_default = fallback_template(
        visual_options, status=status, has_graph=has_graph, has_docs=has_docs
    )
    fallback = _normalize(
        None,
        available,
        allowed_types,
        default_component,
        default_chart_type,
        "fallback",
        default_template=template_default,
    )
    base, key, model = _llm_config()
    if not base or not key:
        return fallback

    table_spec = ((visual_options.get("table") or {}).get("spec") or {})
    context: dict[str, Any] = {
        "question": (question or "")[:300],
        "answer_excerpt": (answer or "")[:800],
        "status": status,
        "available_components": available,
        "placement_options": list(PLACEMENTS),
        "position_options": list(POSITIONS),
        "layout_templates": list(LAYOUT_TEMPLATES),
        "semantics": visual_options.get("semantics") or None,
        "has_graph": bool(has_graph),
        "has_documents": bool(has_docs),
    }
    if chart_block:
        context["chart_options"] = chart_options
        context["chart_preview"] = {
            "title": chart_spec.get("title") or "",
            "categories": [str(c) for c in (chart_spec.get("categories") or [])[:10]],
            "series_names": [
                str(s.get("name") or "") for s in (chart_spec.get("series") or [])[:4]
            ],
            "unit": chart_spec.get("unit") or "",
        }
    if visual_options.get("table"):
        context["table_shape"] = {
            "title": table_spec.get("title") or "",
            "columns": len(table_spec.get("columns") or []),
            "rows": len(table_spec.get("rows") or []),
        }

    system = (
        "你是 V5 知识工作台的 UI 配方选择器。根据问题、回答摘要和数据形态，"
        "在允许的组件与参数中选择本次展示方案；不要改写数据，不要生成新数字。\n"
        "只输出一个 JSON 对象，字段如下：\n"
        '{"visual_component":"chart|table","chart_type":"候选类型或 null",'
        '"visual_placement":"workbench|inline","visual_position":"after_summary|end",'
        '"layout_template":"overview|comparison|investigation|report"}\n'
        "规则：\n"
        "1. visual_component 必须是 available_components 中的一个；图表适合趋势、排名、占比、分布，"
        "表格适合多列明细或逐行查看。\n"
        "2. visual_component=chart 时，chart_type 必须是 chart_options 里的 type；同数据有多种适配类型时"
        "可自由选择，让同一问题每次界面有变化但不牺牲可读性。\n"
        "3. visual_placement：复杂/多系列/需要反复对照的数据优先 workbench（右侧工作区）；"
        "只有简短、直观、能直接辅助结论的图表或小表才选 inline（放在正文里）。\n"
        "4. visual_position 仅在 inline 时生效：after_summary 放在首段结论后，end 放在回答末尾。\n"
        "5. 回答正文不包含 source 或引用 ID 时不要臆造内容。\n"
        "6. layout_template 必须从 layout_templates 中选：单值指标/经营总览/占比趋势选 overview；"
        "预算/目标/多系列对比选 comparison；实体关系、图谱、制度文档等调查型问题选 investigation；"
        "普通文字说明选 report。优先结合 semantics 里的指标类型与推荐理由判断。"
    )
    body = {
        "model": model,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": json.dumps(context, ensure_ascii=False)},
        ],
        "temperature": 0.4,
        "max_tokens": 512,
        "response_format": {"type": "json_object"},
    }
    wait = timeout if timeout is not None else float(os.environ.get("V5_UI_RECIPE_TIMEOUT", "12"))
    parsed = _post_chat(body, wait)
    if not parsed:
        return fallback
    return _normalize(
        parsed,
        available,
        allowed_types,
        default_component,
        default_chart_type,
        "model",
        default_template=template_default,
    )


def resolve_visual(recipe: dict | None, visual_options: dict) -> tuple[dict | None, dict | None]:
    """按配方取出对应的 chart/table 块，并校验图表类型。"""
    if not recipe:
        return None, None
    component = recipe.get("visualComponent")
    if component not in ("chart", "table"):
        return None, None
    block = visual_options.get(component)
    if not block:
        other = "table" if component == "chart" else "chart"
        block = visual_options.get(other)
        if block:
            component = other
    if not block:
        return None, None
    chosen = copy.deepcopy(block)
    if component == "chart":
        spec = chosen.get("spec") or {}
        allowed = [
            o.get("type") for o in (spec.get("chartOptions") or [])
            if isinstance(o, dict) and o.get("type")
        ]
        chart_type = recipe.get("chartType")
        if chart_type in allowed:
            spec["type"] = chart_type
        else:
            chart_type = spec.get("type")
    else:
        chart_type = None
    normalized = {
        "visualComponent": component,
        "chartType": chart_type,
        "visualPlacement": recipe.get("visualPlacement") or "workbench",
        "visualPosition": recipe.get("visualPosition") or "end",
        "layoutTemplate": recipe.get("layoutTemplate") or "report",
        "source": recipe.get("source") or "fallback",
    }
    if recipe.get("reason"):
        normalized["reason"] = recipe["reason"]
    return chosen, normalized
