# -*- coding: utf-8 -*-
"""asset_catalog.py — 资产「类型 → 型号池 + 价格区间」目录

为什么单独一个文件：
    生成器里原来是
        atype = pick(["笔记本", ..., "空调"])
        spec  = pick(["Dell Precision", ..., "iPad"])
    两个池子互相独立，于是会出现「手机 = NVIDIA H100」「空调 = MacBook Pro」这种
    显然错误的数据。类型和型号必须成套定义，且价格区间要跟着类型走
    （一台空调 50 万、一张 GPU 卡 3 千，同样不合理）。

生成器和 p1_asset_repair.py 都从这里取，避免两边各写一套又漂移。
"""

# 类型: (型号池, 最低价, 最高价)  价格单位：元
ASSET_MODELS: dict[str, tuple[list[str], int, int]] = {
    "笔记本": (["ThinkPad X1 Carbon", "MacBook Pro 16", "Dell Latitude 7440",
                "华为 MateBook X Pro", "惠普 EliteBook 840"], 8000, 26000),
    "显示器": (["Dell U2723QE", "LG 27UP850", "明基 PD2705U",
                "AOC U27N3C", "飞利浦 279P1"], 1500, 6000),
    "服务器": (["Dell PowerEdge R750", "浪潮 NF5280M6", "H3C UniServer R4900",
                "华为 TaiShan 2280", "联想 SR650 V2"], 30000, 200000),
    "GPU卡": (["NVIDIA H100", "NVIDIA A800", "NVIDIA A100",
               "昇腾 910B", "NVIDIA L40S"], 80000, 300000),
    "网络设备": (["华为 S5735-L48T4X", "思科 C9300-48P", "H3C S5560X-54C",
                  "锐捷 RG-S5750-48GT4XS", "华为 USG6555E"], 5000, 60000),
    "手机": (["iPhone 15 Pro", "华为 Mate 60 Pro", "小米 14 Pro",
              "OPPO Find X7 Ultra", "vivo X100 Pro"], 4000, 12000),
    "空调": (["格力 KFR-72LW", "美的 KFR-35GW", "大金 FTXR336WC",
              "海尔 KFR-50LW", "奥克斯 KFR-51LW"], 3000, 15000),
    "打印机": (["HP LaserJet M405dn", "佳能 iR-ADV C3530", "兄弟 HL-L5100DN",
                "爱普生 L15158", "富士施乐 C3373C"], 2000, 40000),
}

ASSET_TYPES = list(ASSET_MODELS)


def model_pool(asset_type: str) -> list[str]:
    spec = ASSET_MODELS.get(asset_type)
    return spec[0] if spec else []


def all_models() -> set[str]:
    out: set[str] = set()
    for models, _, _ in ASSET_MODELS.values():
        out.update(models)
    return out


def price_range(asset_type: str) -> tuple[int, int]:
    spec = ASSET_MODELS.get(asset_type)
    return (spec[1], spec[2]) if spec else (1000, 500000)


def is_consistent(asset_type: str, name: str) -> bool:
    """型号是否属于该类型（数据自洽校验用）"""
    pool = model_pool(asset_type)
    return bool(pool) and name in pool
