"""改开题报告的参考文献：按学校规定重排格式和编号。

做的事：
  1. 备份原文件
  2. 正文里「（参考文献 N）」按新编号改（引用顺序决定编号）
  3. 参考文献目录 10 条按规范重写（全角标点、[A]…[C]、[EB/OL]、补页码）

不动：字体、字号、段落样式、正文其它内容。
"""
from __future__ import annotations

import re
import shutil
from pathlib import Path

import docx

SRC = Path(r"E:\毕设\开题报告-盲道状态检测.docx")
BAK = SRC.with_name(SRC.stem + ".bak-20261204.docx")
DST = SRC.with_name(SRC.stem + "-改.docx")

# 旧编号 → 新编号（按正文出现顺序）
REMAP = {10: 1, 1: 2, 2: 3, 4: 4, 3: 5, 5: 6, 6: 7, 7: 8, 8: 9, 9: 10}

NEW_REFS = [
    "[1] 张卫，李振伟，杨晓利．一种结合Gabor滤波器与GLCM的盲道检测方法[J]．计算机技术与发展，2023，33(1)：68～73．",
    "[2] 黄宁霞，朱亮．基于改进Mask RCNN的盲道检测算法[J]．长江信息通信，2025(1)：43～46．",
    "[3] 陈倩倩，王欢，朱敏．基于YOLOv5的盲道和斑马线检测[J]．信息技术与信息化，2022(7)：16～20．",
    "[4] Wang A，Chen H，Liu L，et al．YOLOv10: Real-Time End-to-End Object Detection[EB/OL]．arXiv:2405.14458，2024．",
    "[5] 徐浩闻，李维乾．盲道识别与障碍物检测的多任务模型[J]．计算机与现代化，2026(1)：34～43．",
    "[6] Redmon J，Divvala S，Girshick R，et al．You Only Look Once: Unified, Real-Time Object Detection[A]．"
    "Proceedings of the IEEE Conference on Computer Vision and Pattern Recognition (CVPR)[C]．"
    "Las Vegas：IEEE，2016，779～788．",
    "[7] Redmon J，Farhadi A．YOLOv3: An Incremental Improvement[EB/OL]．arXiv:1804.02767，2018．",
    "[8] Lin T Y，Goyal P，Girshick R，et al．Focal Loss for Dense Object Detection[A]．"
    "Proceedings of the IEEE International Conference on Computer Vision (ICCV)[C]．"
    "Venice：IEEE，2017，2980～2988．",
    "[9] Ronneberger O，Fischer P，Brox T．U-Net: Convolutional Networks for Biomedical Image Segmentation[A]．"
    "Proceedings of the International Conference on Medical Image Computing and Computer-Assisted Intervention (MICCAI)[C]．"
    "Munich：Springer，2015，234～241．",
    "[10] 马文杰，张轩雄．基于深度学习的盲道和盲道障碍物识别算法[J]．电子科技，2024，37(3)：78～86．",
]


def main() -> None:
    if not BAK.exists():
        shutil.copy2(SRC, BAK)
        print(f"备份 → {BAK}")
    else:
        print(f"备份已存在，跳过 → {BAK}")

    d = docx.Document(str(SRC))
    ps = d.paragraphs

    # --- 正文引用编号 ---
    pat = re.compile(r"参考文献\s*(\d+)")
    changed = 0
    for i, p in enumerate(ps):
        if i >= 36:  # 参考文献目录之后不动
            continue
        if not pat.search(p.text):
            continue
        if len(p.runs) != 1:
            print(f"  !! 段 {i} 有 {len(p.runs)} 个 run，跳过")
            continue
        old_text = p.runs[0].text

        def repl(m: re.Match) -> str:
            n = int(m.group(1))
            return f"参考文献 {REMAP.get(n, n)}"

        new_text = pat.sub(repl, old_text)
        if new_text != old_text:
            p.runs[0].text = new_text
            changed += 1
            print(f"  段 {i}: 引用编号更新")

    print(f"正文改了 {changed} 段")

    # --- 参考文献目录 ---
    start = None
    for i, p in enumerate(ps):
        if p.text.strip().startswith("六、参考文献"):
            start = i
            break
    if start is None:
        raise SystemExit("找不到「六、参考文献目录」")

    ref_paras = [p for p in ps[start + 1 :] if re.match(r"^\[\d+\]", p.text.strip())]
    print(f"找到 {len(ref_paras)} 条参考文献段")

    for p, text in zip(ref_paras, NEW_REFS):
        if len(p.runs) == 1:
            p.runs[0].text = text
        else:
            p.text = text
    print(f"重写了 {min(len(ref_paras), len(NEW_REFS))} 条")

    d.save(str(DST))
    print(f"已保存 → {DST}")


if __name__ == "__main__":
    main()
