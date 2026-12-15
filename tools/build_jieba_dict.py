# -*- coding: utf-8 -*-
"""从新数据里长出 jieba 的用户词典。

用法：
    python tools/build_jieba_dict.py

产出：
    data/v5/dict/user_dict.txt   （词 + 词频，jieba.load_userdict 直接吃）

为什么要有这一步：jieba 默认词典不认识「包年包量」「掉卡」「字节跳动」，
会切成「包年/包量」「掉/卡」「字节/跳动」。中文全文检索靠 token 命中，
token 切错了，后面 tsvector 建得再对也查不出来。
"""
import csv
import sys
from collections import Counter
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
DATA = Path(r"D:\模拟数据\新数据")
OUT = ROOT / "data" / "v5" / "dict" / "user_dict.txt"

# 人工补的业务词：数据里成不了列，但问句里会出现的
MANUAL = [
    "张北", "庆阳", "掉卡", "包年包量", "按量", "卡时", "终验", "方案评审", "上线试运行",
    "回款率", "坏账", "账期", "分期开票", "部分开款", "部分回款", "分次回款", "红冲",
    "限流", "扩容", "熔断", "慢请求", "错误率", "可用性", "利用率", "毛利率", "净利率",
    "里程碑", "迭代", "缺陷单", "测试用例", "验收单", "变更单", "项目周报", "复盘",
    "标杆客户", "长尾客户", "流失客户", "线索客户", "在营", "已验收", "交付中", "立项",
    "职级", "薪档", "成本中心", "资金流水", "采购申请", "报销单", "销售佣金", "预算执行",
    "租户", "密钥", "配额", "席位", "订阅", "摊销", "调用量", "算力", "卡组", "机柜",
    "智云科技", "大模型API", "GPU算力", "Agent平台", "行业解决方案",
]


def read_col(path: Path, col: str):
    if not path.exists():
        return
    with open(path, encoding="utf-8-sig", newline="") as f:
        for r in csv.DictReader(f):
            v = (r.get(col) or "").strip()
            if v:
                yield v


def main():
    words = Counter()

    def add(w: str, weight: int = 10):
        w = (w or "").strip()
        if len(w) < 2:
            return
        # 纯数字 / 纯符号不要
        if all(c.isdigit() or not c.isalnum() for c in w):
            return
        words[w] = max(words[w], weight)

    # 1) 中文表名（68 张 CSV 的文件名就是最自然的说法）
    for f in DATA.rglob("*.csv"):
        add(f.stem, 20)

    # 2) 主数据里的名字列
    picks = [
        ("S0_主数据/客户.csv", "name"),
        ("S0_主数据/员工.csv", "name"),
        ("S0_主数据/部门.csv", "name"),
        ("S0_主数据/小组.csv", "name"),
        ("S0_主数据/产品.csv", "name"),
        ("S0_主数据/产品线.csv", "name"),
        ("S0_主数据/职级体系.csv", "level_name"),
        ("S0_主数据/竞品情报.csv", "competitor"),
        ("L1_大模型API平台/模型目录.csv", "model_name"),
        ("L3_Agent平台/Agent应用.csv", "template_name"),
        ("L4_行业解决方案/项目.csv", "product_name"),
        ("L4_行业解决方案/项目.csv", "pm_name"),
    ]
    for rel, col in picks:
        for v in read_col(DATA / rel, col):
            add(v, 30)

    # 3) 指标名（55 个，是问句里最常出现的说法）
    mdict = yaml.safe_load(open(DATA / "指标字典.yaml", encoding="utf-8-sig"))
    for m in mdict.get("metrics", []):
        add(m.get("name", ""), 40)

    # 4) 人工补词
    for w in MANUAL:
        add(w, 50)

    OUT.parent.mkdir(parents=True, exist_ok=True)
    with open(OUT, "w", encoding="utf-8") as f:
        for w, freq in sorted(words.items(), key=lambda kv: (-kv[1], kv[0])):
            f.write(f"{w} {freq}\n")

    print(f"写出 {OUT}")
    print(f"词条 {len(words)} 个")
    print("样例：", "、".join(list(words)[:15]))


if __name__ == "__main__":
    sys.exit(main())
