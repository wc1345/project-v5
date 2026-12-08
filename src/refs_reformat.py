"""按学校规定重排参考文献格式。

规定（成都锦城学院）：
  期刊  [n] 作者．题名[J]．刊名，年，卷(期)：起页～止页．
  论文集 [n] 析出者．析出题名[A]．原文献责任者．原文献题名[C]．出版地：出版者，年，起止页．
  电子   [n] 责任人．题名[EB/OL]．出处，日期．

统一用全角「．」「，」「：」「～」，作者之间用全角逗号。

只改格式，不改内容；缺的页码不编，留 TODO。
"""
from __future__ import annotations

# 原始 10 条：编号 -> 类型、要素
REFS = {
    1: dict(
        kind="J",
        authors=["黄宁霞", "朱亮"],
        title="基于改进Mask RCNN的盲道检测算法",
        journal="长江信息通信",
        year="2025",
        vol="",
        issue="1",
        pages="",  # 缺
    ),
    2: dict(
        kind="J",
        authors=["陈倩倩", "王欢", "朱敏"],
        title="基于YOLOv5的盲道和斑马线检测",
        journal="信息技术与信息化",
        year="2022",
        vol="",
        issue="7",
        pages="",
    ),
    3: dict(
        kind="J",
        authors=["徐浩闻", "李维乾"],
        title="盲道识别与障碍物检测的多任务模型",
        journal="计算机与现代化",
        year="2026",
        vol="",
        issue="1",
        pages="",
    ),
    4: dict(
        kind="EB",
        authors=["Wang A", "Chen H", "Liu L", "et al"],
        title="YOLOv10: Real-Time End-to-End Object Detection",
        source="arXiv:2405.14458",
        date="2024",
        note="arXiv 预印本不是期刊，标识由 [J] 改为 [EB/OL]",
    ),
    5: dict(
        kind="C",
        authors=["Redmon J", "Divvala S", "Girshick R", "et al"],
        title="You Only Look Once: Unified, Real-Time Object Detection",
        conf="Proceedings of the IEEE Conference on Computer Vision and Pattern Recognition (CVPR)",
        place="Las Vegas",
        publisher="IEEE",
        year="2016",
        pages="779-788",
        note="论文集改用 [A]……[C] 式，去掉 [C]//",
    ),
    6: dict(
        kind="EB",
        authors=["Redmon J", "Farhadi A"],
        title="YOLOv3: An Incremental Improvement",
        source="arXiv:1804.02767",
        date="2018",
        note="同上，[J] 改 [EB/OL]",
    ),
    7: dict(
        kind="C",
        authors=["Lin T Y", "Goyal P", "Girshick R", "et al"],
        title="Focal Loss for Dense Object Detection",
        conf="Proceedings of the IEEE International Conference on Computer Vision (ICCV)",
        place="Venice",
        publisher="IEEE",
        year="2017",
        pages="2980-2988",
    ),
    8: dict(
        kind="C",
        authors=["Ronneberger O", "Fischer P", "Brox T"],
        title="U-Net: Convolutional Networks for Biomedical Image Segmentation",
        conf="Proceedings of the International Conference on Medical Image Computing and Computer-Assisted Intervention (MICCAI)",
        place="Munich",
        publisher="Springer",
        year="2015",
        pages="234-241",
    ),
    9: dict(
        kind="J",
        authors=["马文杰", "张轩雄"],
        title="基于深度学习的盲道和盲道障碍物识别算法",
        journal="电子科技",
        year="2024",
        vol="37",
        issue="3",
        pages="",
        note="正文未引用，需补引或将编号前移",
    ),
    10: dict(
        kind="J",
        authors=["张卫", "李振伟", "杨晓利"],
        title="一种结合Gabor滤波器与GLCM的盲道检测方法",
        journal="计算机技术与发展",
        year="2023",
        vol="",
        issue="1",
        pages="",
    ),
}


def fmt_authors(a: list[str]) -> str:
    if not a:
        return ""
    if a[-1] == "et al":
        return "，".join(a[:-1]) + "，et al"
    return "，".join(a)


def render(n: int, r: dict, seq: int) -> str:
    au = fmt_authors(r["authors"])
    if r["kind"] == "J":
        tail = f"{r['journal']}，{r['year']}"
        if r["vol"]:
            tail += f"，{r['vol']}"
        if r["issue"]:
            tail += f"({r['issue']})"
        pages = r["pages"] or "TODO起页～TODO止页"
        return f"[{seq}] {au}．{r['title']}[J]．{tail}：{pages}．"
    if r["kind"] == "C":
        pages = r["pages"].replace("-", "～")
        return (
            f"[{seq}] {au}．{r['title']}[A]．{r['conf']}[C]．"
            f"{r['place']}：{r['publisher']}，{r['year']}，{pages}．"
        )
    if r["kind"] == "EB":
        return f"[{seq}] {au}．{r['title']}[EB/OL]．{r['source']}，{r['date']}．"
    raise ValueError(r["kind"])


# 正文引用顺序（从文档里扫出来的）：10,1,2,4,3,5,6,7,8
CITE_ORDER = [10, 1, 2, 4, 3, 5, 6, 7, 8, 9]

print("=== 按引用顺序重排后的样子 ===\n")
mapping = {}
for seq, old in enumerate(CITE_ORDER, 1):
    mapping[old] = seq
    r = REFS[old]
    line = render(old, r, seq)
    print(line)
    if r.get("note"):
        print(f"      ↑ {r['note']}")
    if "TODO" in line:
        print("      ↑ 缺页码，我没有编，得你从原刊补")
    print()

print("=== 编号对照（旧 → 新）===")
print("  ".join(f"{o}→{n}" for o, n in sorted(mapping.items())))
