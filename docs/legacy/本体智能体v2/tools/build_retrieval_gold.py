# -*- coding: utf-8 -*-
"""build_retrieval_gold.py — 构造 60 题检索评测集（6 域 × 10）。

类型：
  exact       主体 + 原文档类型 + 章节
  paraphrase  主体 + 同义词类型 + 章节（不含原文类型词）
  reason      主体 + 文档类型 + "问题原因"
  code        对象编号 + 文档类型
"""
from __future__ import annotations

import logging
import re
from pathlib import Path

import jieba
import yaml

jieba.setLogLevel(logging.ERROR)

ROOT = Path(__file__).resolve().parents[1]
DOCS = ROOT / "data" / "raw" / "docs"
OUT = DOCS / "retrieval_gold.yaml"

DOC_SYN = {
    "客户拜访纪要": "客户走访记录", "丢单复盘": "未成交复盘", "合同条款解读": "合同条款说明",
    "回款异常处理": "收款异常处理", "竞品分析": "竞争对手分析",
    "技术方案": "技术设计", "实验报告": "实验总结", "Bug 复盘": "缺陷复盘",
    "发版说明": "发布说明", "压测报告": "压力测试报告",
    "项目章程": "项目立项书", "里程碑纪要": "节点会议记录", "验收单": "验收记录",
    "Postmortem": "事故复盘", "投诉复盘": "客诉复盘",
    "成本结构分析": "成本构成分析", "预算说明": "预算解释",
    "资产台账说明": "资产清单说明", "采购制度": "采购规范", "供应商评估": "供应商评价",
    "岗位说明": "职位说明", "绩效说明": "绩效考核说明", "考勤规则": "出勤规定",
    "培训大纲": "培训课程大纲", "薪酬制度": "薪资制度",
    "制度": "规范", "SOP": "操作流程", "FAQ": "常见问题",
    "口径说明": "指标口径解释", "评审记录": "评审纪要",
}
SEC_CN = {"原因": "原因", "例外": "例外", "教训": "教训", "时间线": "时间线",
          "结论": "结论", "背景": "背景", "事实": "事实"}
SEC_SYN = {"原因": "主要原因", "例外": "特殊情况", "教训": "经验总结",
           "时间线": "关键节点", "结论": "最终建议", "背景": "项目背景", "事实": "事实情况"}
GENERIC = set("客户 合同 导致 本次 涉及 记录 属于 需要 文档 表外 信息 问题 原因 "
              "进行 相关 部门 以及 已经 通过 一个 我们 没有 什么 如何 为什么 "
              "其中 这个 那个 可以 不能 由于 因为 所以 目前 后续 报告 说明 内容".split())
CODE = re.compile(r"^(HT|CUST|PRJ|MDL|EXP|EMP|DS|INV|PAY|ODR)-")


def parse(path: Path):
    text = path.read_text(encoding="utf-8")
    meta = yaml.safe_load(text.split("---", 2)[1]) or {}
    body = text.split("---", 2)[2]
    sections, title, buf = {}, "正文", []
    for line in body.splitlines():
        if line.startswith("## "):
            if buf:
                sections[title] = "\n".join(buf).strip()
            title, buf = line[3:].strip(), []
        elif not line.startswith("# "):
            buf.append(line)
    if buf:
        sections[title] = "\n".join(buf).strip()
    return meta, sections, body


def must_of(text: str) -> list[str]:
    out = []
    for t in jieba.cut(text):
        t = t.strip()
        if len(t) < 2 or t in GENERIC or re.fullmatch(r"[\d.\-]+", t):
            continue
        if t not in out:
            out.append(t)
    return out[:4]


def main() -> int:
    by_domain = {}
    for p in sorted(DOCS.glob("*/*.md")):
        by_domain.setdefault(p.parent.name, []).append(p)

    picked = []
    for dom in sorted(by_domain):
        picked.extend(by_domain[dom][:10])

    types = ["exact", "paraphrase", "reason", "code"]
    items = []
    for i, p in enumerate(picked, 1):
        meta, secs, body = parse(p)
        title = meta.get("title") or p.stem
        subject = title.split("·")[0]
        dtype = meta.get("doc_type") or ""
        kind = types[(i - 1) % len(types)]
        sec = "原因"
        if kind == "paraphrase":
            sec = "教训"
        elif kind == "code":
            sec = "事实"

        code = ""
        if kind == "code":
            for ref in meta.get("object_refs") or []:
                if CODE.match(str(ref)) and str(ref) in body:
                    code = str(ref)
                    break
            if not code:
                kind = "exact"

        if kind == "exact":
            q = f"{subject}的{dtype}中，{SEC_CN.get(sec, sec)}部分写了什么？"
        elif kind == "paraphrase":
            q = f"{subject}的{DOC_SYN.get(dtype, dtype)}中，{SEC_SYN.get(sec, sec)}部分提到了什么？"
        elif kind == "reason":
            q = f"{subject}的{dtype}里，问题原因是什么？"
        else:
            q = f"{code} 相关的{dtype}说明了什么？"

        items.append({
            "id": f"R-{i:03d}",
            "role": "boss",
            "question": q,
            "gold_doc": meta.get("doc_id"),
            "gold_domain": meta.get("domain"),
            "type": kind,
            "section": sec,
            "must": must_of(secs.get(sec) or ""),
        })

    OUT.write_text(yaml.safe_dump({"version": "0.1.0", "count": len(items), "items": items},
                                  allow_unicode=True, sort_keys=False, width=1000),
                   encoding="utf-8")
    dist = {}
    for it in items:
        dist[it["type"]] = dist.get(it["type"], 0) + 1
    print(f"retrieval gold={len(items)} -> {OUT}")
    print("types", dist)
    for it in items[:6]:
        print(" ", it["id"], it["type"], it["question"], "->", it["gold_doc"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
