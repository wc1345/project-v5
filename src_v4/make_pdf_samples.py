# -*- coding: utf-8 -*-
"""造两份 PDF 样例，验分流器的两条路：有文字层 / 扫描件。

真实数据里的 PDF 还没到（已让 WorkBuddy 造），但没有样件就没法验
「pdf_text」和「pdf_scan」这两堆判得对不对。这个脚本用 PyMuPDF 现造：

    text.pdf   一面文字、有文字层            → 分流器该判 pdf_text
    scan.pdf   把文字页渲染成图再包成 PDF    → 分流器该判 pdf_scan（要 OCR）

    输出目录 data/v4/_samples/，**不是 raw**：
    样例不能混进真数据，否则 451 行变成 453 行，谁也说不清哪来的。

    python src_v4/make_pdf_samples.py
"""
from __future__ import annotations

import os
import sys

import pymupdf

ROOT = r"E:\项目\1"
OUT = os.path.join(ROOT, "data", "v4", "_samples")

PAGE = """楔石智能（Keystone AI）· 合同验收单

客户：恒远制造                    合同号：CT-2026-001
产品：SteadyServe v2               签署日期：2026-06-08
SLA：首 token P95 ≤ 500ms

验收结论
一、功能验收：通过。知识库问答、权限过滤、跨部门检索三项按合同附件逐条核对。
二、性能验收：通过。首 token P95 实测 420ms，低于承诺的 500ms。
三、遗留问题：历史图纸扫描件 OCR 断行，检索命中率偏低，已转入客户风险台账持续跟踪。

签署人：陈屿                          客户方：梁听
日期：2026-11-20
"""


def main() -> int:
    os.makedirs(OUT, exist_ok=True)

    # ① 有文字层：直接写文字，抽得出来
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_textbox(pymupdf.Rect(60, 60, 540, 780), PAGE, fontsize=11,
                        fontname="china-s", lineheight=1.5)
    text_pdf = os.path.join(OUT, "text_layer.pdf")
    doc.save(text_pdf)
    doc.close()

    # ② 扫描件：先把同一页渲成图，再把图包成 PDF（这就是「拍下来的一页」）
    src = pymupdf.open()
    p = src.new_page()
    p.insert_textbox(pymupdf.Rect(60, 60, 540, 780), PAGE, fontsize=11,
                     fontname="china-s", lineheight=1.5)
    pix = p.get_pixmap(dpi=150)
    img = pix.tobytes("png")
    src.close()

    scan_doc = pymupdf.open()
    scan_page = scan_doc.new_page(width=pix.width * 72 / 150, height=pix.height * 72 / 150)
    scan_page.insert_image(scan_page.rect, stream=img)
    scan_pdf = os.path.join(OUT, "scan_only.pdf")
    scan_doc.save(scan_pdf)
    scan_doc.close()

    # ③ 混合：一份文件里第 1 页有文字层、第 2 页是图。
    # 按整份平均会判错（有字那页或图那页必丢一边），所以必须按页判。
    mix = pymupdf.open()
    p1 = mix.new_page()
    p1.insert_textbox(pymupdf.Rect(60, 60, 540, 780), PAGE, fontsize=11,
                      fontname="china-s", lineheight=1.5)
    p2 = mix.new_page(width=pix.width * 72 / 150, height=pix.height * 72 / 150)
    p2.insert_image(p2.rect, stream=img)
    mix_pdf = os.path.join(OUT, "mixed_pages.pdf")
    mix.save(mix_pdf)
    mix.close()

    for pth in (text_pdf, scan_pdf, mix_pdf):
        print(f"  {os.path.basename(pth):16s} {os.path.getsize(pth):>7d} 字节")
    print(f"\n写好了，放在 {OUT}")
    print("（_samples 不是 raw，别把这三个混进真数据）")
    return 0

if __name__ == "__main__":
    sys.exit(main())
