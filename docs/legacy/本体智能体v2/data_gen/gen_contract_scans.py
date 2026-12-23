# -*- coding: utf-8 -*-
"""gen_contract_scans.py — 合同扫描件式 PDF（批次 C 补）

从 合同/订单/客户 三张表生成"扫描件感"的合同 PDF：
  · 纸张微黄、页面轻微倾斜、扫描噪点、边缘阴影
  · 甲乙双方合同专用章（红色圆章 + 五角星 + 单位名称环排）、手写签名、骑缝章
  · 正文按条款排版：服务内容 / 金额与支付 / 交付验收 / SLA / 保密 / 违约 / 争议解决
输出：新数据/S0_主数据/合同扫描件/合同扫描件_{合同号}_{客户}_{类型}.pdf
"""
from __future__ import annotations

import csv
import math
import random
import sys
from datetime import date
from pathlib import Path

from reportlab.lib.pagesizes import A4
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
from reportlab.pdfgen import canvas

ROOT = Path(__file__).resolve().parents[1]
BASE = ROOT / "新数据"
OUT = BASE / "S0_主数据" / "合同扫描件"
from names_cn import cn as cn_name

pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))
FONT = "STSong-Light"
W, H = A4

VENDOR = "智云科技（杭州）有限公司"
VENDOR_ADDR = "杭州市余杭区文一西路 969 号 3 幢 12 层"
VENDOR_LEGAL = "田超"

SERVICE_DESC = {
    "大模型 API 平台": ("DeepMind 系列大模型 API 服务（Pro / Lite / Vision / Voice）",
                     "按 token 计费的推理接口、密钥与配额管理、调用监控与技术支持"),
    "GPU算力": ("GPU 算力租用与训练托管服务（A800 / H100 / A100 集群）",
              "按卡时计费的算力资源、训练任务托管、集群监控与故障响应"),
    "Agent平台": ("AgentBuilder 低代码智能体平台订阅（含席位与调用量）",
               "平台订阅、应用搭建与发布、席位使用、超额调用与 AgentOps 运维"),
    "NLP 行业解决方案": ("行业解决方案交付（合同审查 / 合规检查 / 智能客服）",
                     "方案设计、系统实施、数据接入、联调测试、上线与验收支持"),
    "CV 行业解决方案": ("视觉行业解决方案交付（身份核验 / 仓储视觉 / 医疗问答）",
                    "场景调研、模型调优、私有化部署、联调测试与验收"),
}


def load(sub: str, name: str) -> list[dict]:
    with open(BASE / sub / f"{cn_name(name)}.csv", encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


DIGITS = "零壹贰叁肆伍陆柒捌玖"
UNITS = ["", "拾", "佰", "仟"]
BIG = ["", "万", "亿"]


def rmb_upper(amount: float) -> str:
    n = int(round(amount))
    if n == 0:
        return "零元整"
    groups, s = [], str(n)
    while s:
        groups.insert(0, s[-4:])
        s = s[:-4]
    out = ""
    for gi, g in enumerate(groups):
        part, zero = "", False
        for i, ch in enumerate(g.rjust(4, "0")):
            d = int(ch)
            if d == 0:
                zero = True
            else:
                if zero and part:
                    part += "零"
                part += DIGITS[d] + UNITS[3 - i]
                zero = False
        if part:
            out += part + BIG[len(groups) - 1 - gi]
    return out + "元整"


def wrap(text: str, max_chars: int) -> list[str]:
    return [text[i:i + max_chars] for i in range(0, len(text), max_chars)]


def noise(c: canvas.Canvas, rng: random.Random, n: int = 260):
    c.saveState()
    c.setFillColorRGB(0.55, 0.55, 0.55)
    for _ in range(n):
        x, y = rng.uniform(0, W), rng.uniform(0, H)
        r = rng.uniform(0.25, 1.15)
        c.setFillAlpha(rng.uniform(0.05, 0.22))
        c.circle(x, y, r, stroke=0, fill=1)
    # 扫描条纹
    c.setStrokeColorRGB(0.9, 0.9, 0.9)
    c.setLineWidth(0.3)
    for _ in range(12):
        y = rng.uniform(0, H)
        c.setStrokeAlpha(rng.uniform(0.05, 0.18))
        c.line(0, y, W, y)
    c.restoreState()


def page_edge(c: canvas.Canvas, rng: random.Random):
    """页面轻微倾斜 + 边缘阴影"""
    c.saveState()
    c.setFillColorRGB(0.88, 0.88, 0.86)
    c.setFillAlpha(0.55)
    c.rect(0, 0, W, 9, stroke=0, fill=1)
    c.rect(W - 7, 0, 7, H, stroke=0, fill=1)
    c.restoreState()


def round_text(c: canvas.Canvas, cx: float, cy: float, r: float, text: str,
               size: float, start_deg: float = 200, span: float = 140):
    n = max(1, len(text) - 1)
    step = span / n
    for i, ch in enumerate(text):
        a = math.radians(start_deg - i * step)
        c.saveState()
        c.translate(cx + r * math.cos(a), cy + r * math.sin(a))
        c.rotate(math.degrees(a) - 90)
        c.setFont(FONT, size)
        c.drawCentredString(0, 0, ch)
        c.restoreState()


def seal(c: canvas.Canvas, cx: float, cy: float, unit: str, rng: random.Random):
    r = 30
    c.saveState()
    c.setStrokeColorRGB(0.78, 0.12, 0.12)
    c.setFillColorRGB(0.78, 0.12, 0.12)
    c.setLineWidth(1.6)
    c.setStrokeAlpha(0.72)
    c.circle(cx, cy, r, stroke=1, fill=0)
    c.setLineWidth(0.6)
    c.circle(cx, cy, r - 3.2, stroke=1, fill=0)
    # 五角星
    c.setFillAlpha(0.72)
    star = []
    for i in range(10):
        ang = math.pi / 2 + i * math.pi / 5
        rr = 7.5 if i % 2 == 0 else 3.1
        star.append((cx + rr * math.cos(ang), cy - 1 + rr * math.sin(ang)))
    p = c.beginPath()
    p.moveTo(*star[0])
    for pt in star[1:]:
        p.lineTo(*pt)
    p.close()
    c.drawPath(p, stroke=0, fill=1)
    # 环排单位名
    c.setFillAlpha(0.72)
    name = unit.replace("有限公司", "有限公司")
    round_text(c, cx, cy, r - 10.5, name, 6.6, start_deg=205, span=130)
    # 中心文字
    c.setFont(FONT, 7.4)
    c.setFillAlpha(0.78)
    c.drawCentredString(cx, cy - 11.5, "合同专用章")
    c.restoreState()


def signature(c: canvas.Canvas, x: float, y: float, rng: random.Random):
    """手写签名（贝塞尔随机笔迹）"""
    c.saveState()
    c.setStrokeColorRGB(0.08, 0.10, 0.38)
    c.setStrokeAlpha(0.85)
    c.setLineWidth(1.1)
    px, py = x, y
    for _ in range(3):
        p = c.beginPath()
        p.moveTo(px, py)
        nx = px + rng.uniform(22, 34)
        p.curveTo(px + 8, py + rng.uniform(6, 14), nx - 10, py + rng.uniform(4, 12),
                  nx, py + rng.uniform(-4, 6))
        c.drawPath(p, stroke=1, fill=0)
        px = nx + rng.uniform(2, 8)
    c.restoreState()


def porphyry(c: canvas.Canvas, rng: random.Random, unit: str):
    """骑缝章：页面右侧半圆"""
    cx = W - 6
    cy = H / 2 + rng.uniform(-20, 20)
    c.saveState()
    c.setStrokeColorRGB(0.78, 0.12, 0.12)
    c.setFillColorRGB(0.78, 0.12, 0.12)
    c.setLineWidth(1.4)
    c.setStrokeAlpha(0.6)
    c.circle(cx, cy, 26, stroke=1, fill=0)
    c.setLineWidth(0.5)
    c.circle(cx, cy, 22, stroke=1, fill=0)
    c.setFont(FONT, 6.4)
    c.setFillAlpha(0.62)
    round_text(c, cx, cy, 18.5, unit, 6.4, start_deg=150, span=90)
    c.drawCentredString(cx - 8, cy - 2, "骑缝")
    c.restoreState()


def text_block(c: canvas.Canvas, x: float, y: float, text: str, size: float = 10.2,
               leading: float = 17.5, max_chars: int = 38, indent: bool = True) -> float:
    c.setFont(FONT, size)
    c.setFillColorRGB(0.08, 0.08, 0.10)
    first = True
    for para in text.split("\n"):
        for line in wrap(para, max_chars - (2 if indent and first else 0)):
            c.drawString(x + (2 * size if indent and first else 0), y, line)
            y -= leading
            first = False
        first = True
    return y


def gen_contract(c: canvas.Canvas, rng: random.Random, ct: dict, cust: dict, orders: list[dict],
                 page_no: int, total: int):
    sign = date.fromisoformat(ct["sign_date"])
    svc, detail = SERVICE_DESC.get(ct["product_line"], (f"{ct['product_line']} 服务", "按合同约定交付"))
    amount = float(ct["total_amount"])
    upper = rmb_upper(amount)
    ctype = ct["type"]

    # 纸张底色
    c.setFillColorRGB(0.965, 0.955, 0.925)
    c.rect(0, 0, W, H, stroke=0, fill=1)
    noise(c, rng)
    page_edge(c, rng)

    c.saveState()
    c.translate(rng.uniform(-2, 2), rng.uniform(-2, 2))
    c.rotate(rng.uniform(-0.55, 0.55))

    if page_no == 1:
        c.setFont(FONT, 8.2)
        c.setFillColorRGB(0.35, 0.35, 0.35)
        c.drawRightString(W - 42, H - 34, f"合同编号：{ct['contract_id']}")
        c.setFont(FONT, 9)
        c.setFillColorRGB(0.55, 0.15, 0.15)
        c.drawString(42, H - 34, "内部归档 · 扫描件")

        c.setFont(FONT, 19)
        c.setFillColorRGB(0.06, 0.06, 0.06)
        title = {"交付": "技术开发与实施服务合同", "框架": "战略合作框架协议",
                 "订阅": "平台订阅服务合同", "试用": "产品试用协议"}.get(ctype, "服务合同")
        c.drawCentredString(W / 2, H - 92, title)
        c.setFont(FONT, 10)
        c.setFillColorRGB(0.2, 0.2, 0.2)
        c.drawCentredString(W / 2, H - 112, f"（{ct['product_line']} · {svc.split('（')[0]}）")

        y = H - 150
        c.setFont(FONT, 10.5)
        c.setFillColorRGB(0.06, 0.06, 0.06)
        c.drawString(52, y, f"甲方（委托方）：{cust['name']}")
        y -= 20
        c.drawString(52, y, f"注册地址：{cust.get('region', '')}（以营业执照登记地址为准）")
        y -= 20
        c.drawString(52, y, f"乙方（受托方）：{VENDOR}")
        y -= 20
        c.drawString(52, y, f"注册地址：{VENDOR_ADDR}")
        y -= 26
        c.setStrokeColorRGB(0.25, 0.25, 0.25)
        c.setLineWidth(0.6)
        c.line(52, y, W - 52, y)
        y -= 26

        y = text_block(c, 52, y,
                       f"鉴于甲方拟采购乙方的{svc}，乙方具备相应资质与交付能力，双方依据《中华人民共和国民法典》"
                       f"及相关法律法规，在平等自愿、诚实信用的基础上，就{ctype}事宜达成如下协议：", max_chars=40)

        y -= 6
        c.setFont(FONT, 11.2)
        c.drawString(52, y, "第一条  服务内容与范围")
        y -= 20
        y = text_block(c, 52, y, f"1.1 乙方向甲方提供：{detail}。\n"
                                f"1.2 服务范围以本合同附件一《服务清单》及双方确认的需求文档为准；"
                                f"超出范围的需求须经书面变更单确认。", max_chars=40)
        y -= 6
        c.setFont(FONT, 11.2)
        c.drawString(52, y, "第二条  合同金额与支付方式")
        y -= 20
        pay = {"交付": "合同生效后 10 个工作日内支付 30% 预付款；上线试运行后支付 60%；终验合格后支付 10% 尾款（质保金）。",
               "框架": "框架协议不约定总金额，具体以双方签署的订单/子合同为准；单笔订单以银行转账方式结算。",
               "订阅": "合同生效后 10 个工作日内一次性支付年度订阅费用；续订须于到期前 30 日确认。",
               "试用": "试用期内不收取费用；试用期届满前 10 日双方书面确认是否转正式订阅，转正后按当期订阅价格结算。"}.get(ctype, "按合同约定支付。")
        y = text_block(c, 52, y,
                       f"2.1 合同总金额：人民币 {amount:,.2f} 元（大写：{upper}）。\n"
                       f"2.2 支付方式：{pay}\n"
                       f"2.3 乙方收款后 5 个工作日内开具增值税专用发票（税率 6%）。", max_chars=40)
        y -= 6
        c.setFont(FONT, 11.2)
        c.drawString(52, y, "第三条  服务期限")
        y -= 20
        text_block(c, 52, y, f"3.1 服务期限自 {ct['start_date']} 起至 {ct['expiry_date']} 止。\n"
                            f"3.2 到期前 30 日双方可协商续签；未续签的，服务自到期日终止。", max_chars=40)
    else:
        c.setFont(FONT, 8.2)
        c.setFillColorRGB(0.35, 0.35, 0.35)
        c.drawRightString(W - 42, H - 34, f"合同编号：{ct['contract_id']}")

        y = H - 80
        c.setFont(FONT, 11.2)
        c.setFillColorRGB(0.06, 0.06, 0.06)
        c.drawString(52, y, "第四条  交付、验收与 SLA")
        y -= 22
        y = text_block(c, 52, y,
                       "4.1 乙方按双方确认的里程碑计划交付，里程碑包含方案评审、POC 通过、上线试运行与终验。\n"
                       "4.2 甲方应在交付物提交后 10 个工作日内完成验收；逾期未提出书面异议视为验收通过。\n"
                       "4.3 服务可用性不低于 99.5%，故障响应时间不超过 45 分钟，未达标的按当月服务费的 10% 抵扣。", max_chars=40)
        y -= 8
        c.setFont(FONT, 11.2)
        c.drawString(52, y, "第五条  保密与数据安全")
        y -= 22
        y = text_block(c, 52, y,
                       "5.1 双方对合作中知悉的对方商业秘密、技术资料与客户数据承担保密义务，保密期限为合同终止后 3 年。\n"
                       "5.2 甲方数据仅用于本合同约定的服务，未经书面授权不得用于模型训练。\n"
                       "5.3 乙方应遵守《数据安全法》《个人信息保护法》及甲方所在地监管要求。", max_chars=40)
        y -= 8
        c.setFont(FONT, 11.2)
        c.drawString(52, y, "第六条  违约责任与争议解决")
        y -= 22
        y = text_block(c, 52, y,
                       "6.1 任何一方违约，应赔偿守约方因此遭受的直接损失，累计赔偿上限为合同总金额的 30%。\n"
                       "6.2 因不可抗力导致不能履行的，双方协商延期或终止，互不承担违约责任。\n"
                       "6.3 争议由双方协商解决；协商不成的，提交杭州仲裁委员会按其规则仲裁，裁决为终局。", max_chars=40)
        y -= 8
        c.setFont(FONT, 11.2)
        c.drawString(52, y, "第七条  其他")
        y -= 22
        y = text_block(c, 52, y,
                       "7.1 本合同附件、订单、变更单与本合同具有同等法律效力。\n"
                       "7.2 本合同一式肆份，甲乙双方各执贰份，自双方盖章之日起生效。", max_chars=40)

        # 签署区
        y = min(y, 300)
        c.setFont(FONT, 10.5)
        c.drawString(56, y, f"甲方（盖章）：{cust['name']}")
        c.drawString(320, y, f"乙方（盖章）：{VENDOR}")
        seal(c, 132, y - 52, cust["name"], rng)
        seal(c, 396, y - 52, VENDOR, rng)
        c.setFont(FONT, 9.6)
        c.drawString(56, y - 96, "授权代表（签字）：")
        signature(c, 150, y - 92, rng)
        c.drawString(320, y - 96, "授权代表（签字）：")
        signature(c, 414, y - 92, rng)
        c.drawString(56, y - 124, f"签署日期：{sign.year} 年 {sign.month} 月 {sign.day} 日")
        c.drawString(320, y - 124, f"签署日期：{sign.year} 年 {sign.month} 月 {sign.day} 日")
        # 手写体日期（扫描件感）
        c.setFont(FONT, 10.6)
        c.setFillColorRGB(0.10, 0.10, 0.45)
        c.drawString(150, y - 124, f"{sign.year}.{sign.month:02d}.{sign.day:02d}")
        c.drawString(414, y - 124, f"{sign.year}.{sign.month:02d}.{sign.day:02d}")
        c.setFillColorRGB(0.08, 0.08, 0.10)

        # 附件与订单
        c.setFont(FONT, 9.4)
        if orders:
            c.drawString(52, y - 160, "附件二《订单明细》（节选）：")
            oy = y - 180
            for o in orders[:4]:
                c.drawString(70, oy, f"{o['order_id']}　{o['order_date']}　"
                                     f"人民币 {float(o['amount']):,.2f} 元　{o['status']}")
                oy -= 17
        porphyry(c, rng, VENDOR)

    # 页脚
    c.setFont(FONT, 8.4)
    c.setFillColorRGB(0.35, 0.35, 0.35)
    c.drawCentredString(W / 2, 34, f"第 {page_no} 页  共 {total} 页")
    c.setFont(FONT, 7.2)
    c.drawString(42, 20, "本页为电子归档扫描件，与纸质原件具有同等效力")
    c.restoreState()


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    contracts = load("S0_主数据", "contract")
    orders = load("S0_主数据", "order")
    custs = {r["name"]: r for r in load("S0_主数据", "customer")}

    # 全量：147 份合同（框架/交付/订阅/试用/已终止全类型）
    picked = sorted(contracts, key=lambda r: (r["sign_date"], r["contract_id"]))

    OUT.mkdir(parents=True, exist_ok=True)
    n_page = 0
    for i, ct in enumerate(picked, 1):
        rng = random.Random(f"SCAN:{ct['contract_id']}")
        cust = custs.get(ct["customer_name"], {"name": ct["customer_name"], "region": ""})
        ords = [o for o in orders if o["contract_id"] == ct["contract_id"]]
        fname = f"合同扫描件_{ct['contract_id']}_{ct['customer_name']}_{ct['type']}.pdf"
        p = OUT / fname
        c = canvas.Canvas(str(p), pagesize=A4)
        c.setTitle(f"{ct['customer_name']}·{ct['type']}合同（{ct['contract_id']}）")
        c.setAuthor(VENDOR)
        for page in (1, 2):
            gen_contract(c, rng, ct, cust, ords, page, 2)
            c.showPage()
            n_page += 1
        c.save()
    print(f"合同扫描件生成完成：{len(picked)} 份 / {n_page} 页 → {OUT}")


if __name__ == "__main__":
    main()
