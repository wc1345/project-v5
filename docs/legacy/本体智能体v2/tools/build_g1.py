# -*- coding: utf-8 -*-
"""build_g1.py — 构造 G1 语料增量评测集（20 题）。

选 20 篇文档，从 §原因 抽取必须命中的关键词；
问题模板不包含答案，只包含主体 + 文档类型。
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
OUT = DOCS / "g1_gold.yaml"

GENERIC = set("客户 合同 导致 本次 涉及 记录 属于 需要 文档 表外 信息 问题 原因 "
              "进行 相关 部门 以及 已经 通过 一个 我们 没有 什么 如何 为什么 "
              "其中 这个 那个 可以 不能 由于 因为 所以 目前 后续 已经 进行 "
              "签署 窗口 后移 不在 结构化 字段 该 已 "
              "成本 训练 数据 版本 资产 考勤 规则 采购 组织 内部 调整 历史 "
              "项目 系统 服务 模型 时间 管理 要求 标准 内容 结果 影响 风险 "
              "方案 流程 制度 条款 业务 工作 情况 实验 负责人 相关 变化 "
              "员工 部门 合同 客户 公司 业务 平台 产品 技术 质量".split())


def parse(path: Path) -> tuple[dict, dict[str, str]]:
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
    return meta, sections


REASON_KEYS = [
    ("客户预算审批延期", ["预算", "审批", "延期"]),
    ("竞品以更低报价", ["竞品", "报价", "比价"]),
    ("客户内部组织调整", ["组织", "调整", "更换"]),
    ("数据出境条款", ["数据出境", "法务", "条款"]),
    ("长上下文压测", ["长上下文", "压测", "超时"]),
    ("训练数据版本回滚", ["版本", "回滚", "复现"]),
    ("推理服务显存", ["显存", "OOM", "峰值"]),
    ("评测集口径", ["评测集", "口径", "不可比"]),
    ("关键接口联调", ["接口", "联调", "延期"]),
    ("客户侧验收标准", ["验收", "标准", "范围"]),
    ("第三方供应商交付", ["供应商", "批次", "质量"]),
    ("上线窗口与客户", ["上线", "窗口", "高峰"]),
    ("预算科目拆分", ["科目", "拆分", "归集"]),
    ("云账单计费", ["云账单", "计费", "超出"]),
    ("资产折旧", ["折旧", "年限", "税务"]),
    ("供应商付款条件", ["付款条件", "现金流"]),
    ("部门编制冻结", ["编制", "冻结", "招聘"]),
    ("关键岗位离职", ["离职", "交接"]),
    ("考勤规则调整", ["考勤", "重算"]),
    ("培训预算缩减", ["培训", "预算", "线上"]),
    ("制度条款与现行流程", ["制度", "流程", "冲突"]),
    ("口径说明未同步", ["口径", "报表"]),
    ("评审记录缺少", ["评审", "签字"]),
    ("FAQ 过期", ["FAQ", "过期"]),
]


def keywords(reason: str) -> list[str]:
    for prefix, keys in REASON_KEYS:
        if prefix in reason:
            return list(keys)
    out = []
    for t in jieba.cut(reason):
        t = t.strip()
        if len(t) < 2 or t in GENERIC or re.fullmatch(r"[\d.\-]+", t):
            continue
        if t not in out:
            out.append(t)
    return out[:4]


def main() -> int:
    by_domain: dict[str, list[Path]] = {}
    for p in sorted(DOCS.glob("*/*.md")):
        by_domain.setdefault(p.parent.name, []).append(p)

    picked = []
    idx = 0
    while len(picked) < 20:
        added = False
        for dom in sorted(by_domain):
            if idx < len(by_domain[dom]) and len(picked) < 20:
                picked.append(by_domain[dom][idx])
                added = True
        if not added:
            break
        idx += 1

    items = []
    for i, p in enumerate(picked, 1):
        meta, secs = parse(p)
        reason = secs.get("原因") or ""
        must = keywords(reason)
        if not must:
            must = [reason[:8]] if reason else []
        title = meta.get("title") or p.stem
        subject = title.split("·")[0]
        q = f"{subject}的{meta.get('doc_type')}里，问题原因是什么？"
        items.append({
            "id": f"G1-{i:02d}",
            "role": "boss",
            "question": q,
            "gold_doc": meta.get("doc_id"),
            "gold_domain": meta.get("domain"),
            "must": must,
            "reason": reason[:120],
        })

    OUT.write_text(yaml.safe_dump({"version": "0.1.0", "count": len(items), "items": items},
                                  allow_unicode=True, sort_keys=False, width=1000),
                   encoding="utf-8")
    print(f"g1 gold={len(items)} -> {OUT}")
    for it in items[:5]:
        print(" ", it["id"], it["question"], it["gold_doc"], it["must"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
