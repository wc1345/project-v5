"""把正文里的「（参考文献 N）」改成右上角角标 [N]。

规定第 1 条：被引用的参考文献序号置于所引用部分的右上角，如「……研究表明[1]。」

做法：不动段落格式，把原来那个 run 拆成几段 XML 片段，
上标那段加 w:vertAlign=superscript。
"""
from __future__ import annotations

import re
from copy import deepcopy
from pathlib import Path

import docx
from docx.oxml.ns import qn

SRC = Path(r"E:\毕设\开题报告-盲道状态检测-改.docx")
PAT = re.compile(r"（参考文献\s*(\d+)）")


def rebuild(p, parts: list[tuple[str, bool]]) -> None:
    """把段落第一个 run 替换成 parts 里的多段（可混上标）。"""
    tmpl = p.runs[0]._element
    parent = tmpl.getparent()
    idx = list(parent).index(tmpl)

    for k, (txt, sup) in enumerate(parts):
        el = deepcopy(tmpl)
        for t in el.findall(qn("w:t")):
            el.remove(t)
        t = el.makeelement(qn("w:t"), {})
        t.text = txt
        t.set(qn("xml:space"), "preserve")

        rPr = el.find(qn("w:rPr"))
        if rPr is None:
            rPr = el.makeelement(qn("w:rPr"), {})
            el.insert(0, rPr)
        rPr.addnext(t)

        if sup:
            va = rPr.find(qn("w:vertAlign"))
            if va is None:
                va = rPr.makeelement(qn("w:vertAlign"), {})
                rPr.append(va)
            va.set(qn("w:val"), "superscript")

        parent.insert(idx + k, el)
    parent.remove(tmpl)


def main() -> None:
    d = docx.Document(str(SRC))
    n = 0
    for p in d.paragraphs:
        if not PAT.search(p.text):
            continue
        if len(p.runs) != 1:
            print(f"  跳过（{len(p.runs)} runs）：{p.text[:30]}")
            continue
        text = p.runs[0].text
        parts: list[tuple[str, bool]] = []
        last = 0
        for m in PAT.finditer(text):
            if m.start() > last:
                parts.append((text[last : m.start()], False))
            parts.append((f"[{m.group(1)}]", True))
            last = m.end()
        if last < len(text):
            parts.append((text[last:], False))
        rebuild(p, parts)
        n += 1
        print(f"  改好一段：{''.join(x for x, _ in parts)[:40]}…")

    d.save(str(SRC))
    print(f"\n共 {n} 段，已保存 → {SRC}")


if __name__ == "__main__":
    main()
