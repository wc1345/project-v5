# -*- coding: utf-8 -*-
"""Build the 2026-12-21 V5 project status deck from the latest verified assets."""
from __future__ import annotations

from pathlib import Path

from PIL import Image as PILImage
from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.dml import MSO_LINE_DASH_STYLE
from pptx.enum.shapes import MSO_CONNECTOR, MSO_SHAPE
from pptx.enum.text import MSO_ANCHOR, PP_ALIGN
from pptx.oxml.ns import qn
from pptx.util import Inches, Pt
from lxml import etree

ROOT = Path(__file__).resolve().parents[2]
ASSETS = Path(__file__).resolve().parent
OUT = ROOT / "docs" / "V5项目整体进展汇报_2026-12-21.pptx"

# ---------- palette ----------
INK = "102A2B"
INK_SOFT = "214442"
TEAL = "0B7A68"
TEAL_DARK = "075A50"
MINT = "E3F4EC"
MINT2 = "CFECE1"
TEAL_LIGHT = "82D4BF"
PAPER = "F8F6F1"
WHITE = "FFFFFF"
LINE = "D6E0D9"
MUTED = "667875"
AMBER = "D98628"
AMBER_BG = "FBEEDB"
FONT_CN = "Microsoft YaHei"
FONT_CODE = "Consolas"

TOTAL = 13
prs = Presentation()
prs.slide_width = Inches(13.333)
prs.slide_height = Inches(7.5)
BLANK = prs.slide_layouts[6]
prs.core_properties.title = "V5 企业知识图谱与知识工作台 · 项目整体进展汇报"
prs.core_properties.subject = "2026-12-21 周会汇报"
prs.core_properties.author = "项目组"
prs.core_properties.keywords = "V5, 企业知识图谱, 智能体, 权限, 项目汇报"


def C(value: str) -> RGBColor:
    return RGBColor.from_string(value)


def set_font(run, size: float = 12, bold: bool = False, color: str = INK,
             name: str = FONT_CN, italic: bool = False) -> None:
    f = run.font
    f.name = name
    f.size = Pt(size)
    f.bold = bold
    f.italic = italic
    f.color.rgb = C(color)
    rpr = run._r.get_or_add_rPr()
    for tag in ("a:ea", "a:cs"):
        el = rpr.find(qn(tag))
        if el is None:
            el = etree.SubElement(rpr, qn(tag))
        el.set("typeface", name)
    rpr.set("lang", "zh-CN")


def add_text(slide, x: float, y: float, w: float, h: float, paras: list[dict],
             *, anchor=MSO_ANCHOR.TOP, margins=(0.0, 0.0, 0.0, 0.0),
             wrap: bool = True):
    box = slide.shapes.add_textbox(Inches(x), Inches(y), Inches(w), Inches(h))
    tf = box.text_frame
    tf.clear()
    tf.word_wrap = wrap
    tf.vertical_anchor = anchor
    tf.margin_left = Inches(margins[0])
    tf.margin_top = Inches(margins[1])
    tf.margin_right = Inches(margins[2])
    tf.margin_bottom = Inches(margins[3])
    for i, spec in enumerate(paras):
        p = tf.paragraphs[0] if i == 0 else tf.add_paragraph()
        p.alignment = spec.get("align", PP_ALIGN.LEFT)
        if "before" in spec:
            p.space_before = Pt(spec["before"])
        if "after" in spec:
            p.space_after = Pt(spec["after"])
        if "line_spacing" in spec:
            p.line_spacing = spec["line_spacing"]
        runs = spec.get("runs")
        if runs is None:
            runs = [(spec.get("text", ""), {})]
        for text, sty in runs:
            run = p.add_run()
            run.text = text
            set_font(
                run,
                size=sty.get("size", spec.get("size", 12)),
                bold=sty.get("bold", spec.get("bold", False)),
                color=sty.get("color", spec.get("color", INK)),
                name=sty.get("font", spec.get("font", FONT_CN)),
                italic=sty.get("italic", spec.get("italic", False)),
            )
    return box


def add_shape(slide, x: float, y: float, w: float, h: float, *, fill: str | None = None,
              line: str | None = None, line_w: float = 0.75, kind=MSO_SHAPE.ROUNDED_RECTANGLE,
              radius: float | None = None):
    shp = slide.shapes.add_shape(kind, Inches(x), Inches(y), Inches(w), Inches(h))
    if fill is None:
        shp.fill.background()
    else:
        shp.fill.solid()
        shp.fill.fore_color.rgb = C(fill)
    if line is None:
        shp.line.fill.background()
    else:
        shp.line.color.rgb = C(line)
        shp.line.width = Pt(line_w)
    if kind == MSO_SHAPE.ROUNDED_RECTANGLE and radius is not None:
        try:
            shp.adjustments[0] = radius
        except Exception:
            pass
    shp.shadow.inherit = False
    return shp


def add_line(slide, x1: float, y1: float, x2: float, y2: float, *, color: str = LINE,
             width: float = 0.75, dash=None):
    conn = slide.shapes.add_connector(MSO_CONNECTOR.STRAIGHT, Inches(x1), Inches(y1), Inches(x2), Inches(y2))
    conn.line.color.rgb = C(color)
    conn.line.width = Pt(width)
    if dash is not None:
        conn.line.dash_style = dash
    return conn


def new_slide(dark: bool = False):
    slide = prs.slides.add_slide(BLANK)
    bg = slide.background.fill
    bg.solid()
    bg.fore_color.rgb = C(INK if dark else PAPER)
    return slide


def add_footer(slide, number: int, *, dark: bool = False):
    col = "9CB8AE" if dark else MUTED
    ln = "2A504A" if dark else LINE
    add_line(slide, 0.6, 7.08, 12.73, 7.08, color=ln, width=0.55)
    add_text(slide, 0.6, 7.16, 8.8, 0.2,
             [{"text": "V5 企业知识图谱 · 项目进展汇报   2026.12.21", "size": 8.3, "color": col}])
    add_text(slide, 11.55, 7.16, 1.18, 0.2,
             [{"text": f"{number:02d} / {TOTAL:02d}", "size": 8.3, "color": col, "align": PP_ALIGN.RIGHT}])


def add_header(slide, number: int, section: str, title: str, subtitle: str | None = None,
               *, title_size: float = 28):
    add_text(slide, 0.6, 0.38, 7.0, 0.24,
             [{"runs": [(f"{number:02d}  /  {section}", {"size": 10, "bold": True, "color": TEAL,
                                                                 "font": "Aptos"})]}])
    add_text(slide, 0.6, 0.63, 12.13, 0.55,
             [{"text": title, "size": title_size, "bold": True, "color": INK}])
    if subtitle:
        add_text(slide, 0.6, 1.16, 12.13, 0.34,
                 [{"text": subtitle, "size": 12.2, "color": MUTED}])
    # a small visual anchor at top right
    add_shape(slide, 12.12, 0.39, 0.58, 0.27, fill=None, line=LINE, kind=MSO_SHAPE.ROUNDED_RECTANGLE, radius=0.5)
    add_text(slide, 12.15, 0.43, 0.52, 0.18,
             [{"text": "V5", "size": 9.8, "bold": True, "color": TEAL, "align": PP_ALIGN.CENTER, "font": "Aptos"}])


def add_notes(slide, text: str):
    slide.notes_slide.notes_text_frame.text = text


def add_picture_fit(slide, path: Path, x: float, y: float, w: float, h: float, *, frame: bool = True):
    with PILImage.open(path) as im:
        iw, ih = im.size
    scale = min(w / iw, h / ih)
    dw, dh = iw * scale, ih * scale
    px = x + (w - dw) / 2
    py = y + (h - dh) / 2
    if frame:
        add_shape(slide, px - 0.045, py - 0.045, dw + 0.09, dh + 0.09, fill=WHITE, line=LINE,
                  line_w=0.6, radius=0.015)
    slide.shapes.add_picture(str(path), Inches(px), Inches(py), width=Inches(dw), height=Inches(dh))
    return px, py, dw, dh


def pill(slide, x: float, y: float, w: float, h: float, text: str, *, fill: str = TEAL,
         color: str = WHITE, size: float = 9.4, bold: bool = True, line: str | None = None):
    add_shape(slide, x, y, w, h, fill=fill, line=line, radius=0.5)
    add_text(slide, x + 0.04, y, w - 0.08, h,
             [{"text": text, "size": size, "bold": bold, "color": color, "align": PP_ALIGN.CENTER}],
             anchor=MSO_ANCHOR.MIDDLE)


# ============================================================
# 01 — cover
# ============================================================
slide = new_slide(dark=True)
# a soft field for the relationship network
add_shape(slide, 7.62, 0.63, 5.7, 6.2, fill="123330", line=None, kind=MSO_SHAPE.OVAL)
NET_CENTER = (10.58, 3.78, 0.52)
nodes = [
    (9.20, 2.17, 0.20), (10.05, 1.37, 0.14), (11.14, 1.56, 0.18),
    (12.08, 2.28, 0.13), (12.40, 3.38, 0.22), (12.03, 4.38, 0.14),
    (11.25, 5.20, 0.17), (10.15, 5.70, 0.13), (9.16, 5.25, 0.20),
    (8.55, 4.35, 0.13), (8.45, 3.27, 0.16), (9.10, 2.92, 0.12),
    (9.82, 2.74, 0.16), (10.33, 2.83, 0.12), (9.53, 3.72, 0.11),
    (11.14, 2.83, 0.15), (11.46, 3.55, 0.12), (10.77, 4.48, 0.17),
    (9.72, 4.63, 0.12), (11.76, 3.88, 0.12), (9.80, 1.98, 0.10),
]
edges = [
    (0, 12), (12, 13), (13, 15), (15, 16), (16, 19), (19, 5), (5, 6), (6, 7),
    (7, 8), (8, 18), (18, 17), (17, 16), (17, 9), (9, 10), (10, 11), (11, 0),
    (1, 12), (2, 15), (3, 19), (4, 16), (4, 5), (10, 14), (14, 12), (14, 17),
    (13, 4), (18, 9), (8, 10),
]
# nodes network coordinates above are design coordinates; centre node drawn separately
for a, b in edges:
    xa, ya, _ = nodes[a]
    xb, yb, _ = nodes[b]
    add_line(slide, xa, ya, xb, yb, color="1D4943", width=0.8)
for x, y, r in nodes:
    add_line(slide, NET_CENTER[0], NET_CENTER[1], x, y, color="20534B", width=0.65)
add_shape(slide, NET_CENTER[0] - NET_CENTER[2] / 2, NET_CENTER[1] - NET_CENTER[2] / 2,
          NET_CENTER[2], NET_CENTER[2], fill=TEAL_LIGHT, line=None, kind=MSO_SHAPE.OVAL)
for i, (x, y, r) in enumerate(nodes):
    col = TEAL_LIGHT if i % 4 in (0, 1) else ("5CAA99" if i % 4 == 2 else "397E72")
    add_shape(slide, x - r / 2, y - r / 2, r, r, fill=col, line=None, kind=MSO_SHAPE.OVAL)
# faint network labels
for label, lx, ly in [("SOURCES", 8.78, 1.73), ("TOOLS", 12.18, 4.78), ("ANSWERS", 9.98, 6.13),
                       ("CONTEXT", 7.83, 3.63)]:
    add_text(slide, lx, ly, 1.1, 0.2,
             [{"text": label, "size": 8.2, "bold": True, "color": "6D9E94", "font": "Aptos"}])

add_text(slide, 0.82, 0.73, 7.1, 0.28,
         [{"text": "V5  /  项目总体进展汇报", "size": 11.2, "bold": True, "color": TEAL_LIGHT, "font": "Aptos"}])
add_text(slide, 0.8, 1.27, 7.6, 1.75,
         [{"text": "企业知识图谱", "size": 46, "bold": True, "color": WHITE},
          {"text": "与知识工作台 V5", "size": 46, "bold": True, "color": WHITE}])
add_line(slide, 0.84, 3.32, 1.42, 3.32, color=TEAL_LIGHT, width=2.0)
add_text(slide, 0.82, 3.57, 7.2, 0.8,
         [{"text": "把数据、文档和图谱，变成可核对、可追溯的回答", "size": 19, "color": MINT}])
add_text(slide, 0.82, 4.68, 7.3, 0.36,
         [{"text": "不是单点 Demo：从数据底座到体验层，一条完整闭环。", "size": 13.0, "color": "A8C8BE"}])
add_text(slide, 0.82, 5.73, 7.2, 0.3,
         [{"text": "2026.12.21（周一）  ·  项目组", "size": 13.5, "bold": True, "color": WHITE}])
add_text(slide, 0.82, 6.73, 7.7, 0.25,
         [{"text": "DATA   /   RETRIEVAL   /   AGENT   /   EVIDENCE   /   EXPERIENCE",
           "size": 8.7, "color": "6E9B91", "font": "Aptos"}])
add_text(slide, 10.18, 6.95, 2.42, 0.24,
         [{"text": "main @ 86a723d", "size": 8.8, "color": "7DB2A6", "align": PP_ALIGN.RIGHT, "font": "Aptos"}])
add_notes(slide, "开场只讲主线：这不是一个单点问答 Demo，而是一条从数据底座、检索、工具、智能体到体验与权限的完整闭环。"
                 "今天汇报的重点是已经做了什么、每条链路怎么跑通，以及最新版怎么交付和继续推进。"
                 "封面右侧的关系网络对应项目里的两套视图：既有关系图谱，也有把不同工具组织起来的连接关系。")


# ============================================================
# 02 — project now / what was built
# ============================================================
slide = new_slide()
add_header(slide, 1, "项目总览", "项目现在是什么：一条能演示、能追溯的闭环",
           "不是给数据看板套一个对话框；是从源数据到一句话结论、再到证据与下一步追问。")

cards = [
    ("01", "数据可用", "同一批源数据，三套可查询视图", [
        "关系表：68 张业务表 + 字段 / 外键 / 索引",
        "文档：切块、向量、关键词索引，带权限标签",
        "图谱：本体 + 节点 / 边，可查关系、可展开",
        "交付：数据、chunks、dump、LFS 图入库",
    ]),
    ("02", "问题可答", "从中文问题到结构化结果", [
        "文档 / 图谱 / 表格 / 指标 / 判断，五类工具链",
        "答案不是一段散文：数字卡、图表、表格、来源",
        "点来源看证据；图表联动筛选；结果可导出",
        "支持继续追问、打开工作区、切换到图谱",
    ]),
    ("03", "结果可信", "权限在服务端裁定，结论可回源", [
        "角色 + 个人销售账号；表格、文档、图谱统一过滤",
        "行级归属：本人合同、客户、订单、回款",
        "字段脱敏；敏感表挡住 SQL，改走会过滤的工具",
        "verify 重算；compare / assess 只取事实",
    ]),
]
for i, (num, title, sub, bullets) in enumerate(cards):
    x = 0.6 + i * 4.08
    add_shape(slide, x, 1.68, 3.96, 2.8, fill=WHITE, line=LINE, radius=0.055)
    add_shape(slide, x, 1.68, 3.96, 0.06, fill=[TEAL, "248A77", "4BAF99"][i], line=None, radius=0.0)
    add_text(slide, x + 0.22, 1.86, 0.6, 0.24,
             [{"text": num, "size": 10.3, "bold": True, "color": TEAL, "font": "Aptos"}])
    add_text(slide, x + 0.22, 2.15, 3.5, 0.38,
             [{"text": title, "size": 19, "bold": True, "color": INK}])
    add_text(slide, x + 0.22, 2.57, 3.48, 0.3,
             [{"text": sub, "size": 11.2, "color": MUTED}])
    paras = [{"text": "•  " + b, "size": 10.6, "color": INK_SOFT, "after": 2.1, "line_spacing": 1.03}
             for b in bullets]
    add_text(slide, x + 0.22, 3.05, 3.52, 1.28, paras)

add_text(slide, 0.62, 4.80, 9.5, 0.26,
         [{"text": "从 0 到 1 的主线：按小阶段交付，每一步都能演示", "size": 11.7, "bold": True, "color": INK}])
phases = [
    ("P1", "文档 + 图谱问答", "三工具 · 角色与文档权限 · SSE / OpenUI"),
    ("P2", "经营指标 + 通用表格", "ask · find_rows / aggregate · 图表 / 来源"),
    ("P2.2c", "角色与个人销售", "表白名单 · 行级归属 · 本人指标"),
    ("P3", "判断类工具", "verify / profile / compare / assess"),
    ("最新版", "数据可复制 + 新入口", "8771 数据 MCP · 权限包 · 数据快照"),
]
for i, (phase, head, detail) in enumerate(phases):
    x = 0.6 + i * 2.45
    add_shape(slide, x, 5.18, 2.33, 1.43, fill=WHITE, line=LINE, radius=0.06)
    pill(slide, x + 0.15, 5.31, 0.60 if len(phase) <= 2 else 0.82, 0.25, phase, fill=MINT, color=TEAL,
         size=8.8, bold=True)
    add_text(slide, x + 0.15, 5.65, 2.02, 0.3,
             [{"text": head, "size": 12.0, "bold": True, "color": INK}])
    add_text(slide, x + 0.15, 5.98, 2.05, 0.54,
             [{"text": detail, "size": 9.2, "color": MUTED, "line_spacing": 1.02}])
add_text(slide, 0.6, 6.79, 12.1, 0.2,
         [{"text": "每一步都保留了可回滚的小阶段；下面先看整体结构，再看每层具体做了什么。",
           "size": 9.4, "color": MUTED}])
add_footer(slide, 2)
add_notes(slide, "先用三句话说明现状：数据已经进得来（三套视图），问题已经能答（结构化答案 + 证据），结果已经敢用（权限 + 核验）。"
                 "然后把底部五个阶段串起来，说明这是多轮交付逐步垒起来的：P1 打通文档与图谱，P2 接指标和通用表格，P2.2c 把权限做到个人，P3 做核对与判断，最新版补上数据交付和数据 MCP。"
                 "后面不逐项念指标，主要展示每层具体做了什么。")


# ============================================================
# 03 — architecture
# ============================================================
slide = new_slide()
add_header(slide, 2, "整体架构", "整体架构：五层一条链，按层可替换",
           "问题向下走，证据向上回；层与层之间用稳定接口解耦。")

LBL_X = 0.6
LBL_W = 1.22
CONT_X = 1.94
CONT_W = 10.79


def layer_label(y: float, h: float, num: str, label: str, *, fill: str = TEAL):
    add_shape(slide, LBL_X, y, LBL_W, h, fill=fill, line=None, radius=0.07)
    add_text(slide, LBL_X + 0.06, y + 0.06, LBL_W - 0.12, h - 0.12,
             [{"text": num, "size": 9.5, "bold": True, "color": MINT2, "align": PP_ALIGN.CENTER, "font": "Aptos"},
              {"text": label, "size": 13.2, "bold": True, "color": WHITE, "align": PP_ALIGN.CENTER}],
             anchor=MSO_ANCHOR.MIDDLE)


def component(x: float, y: float, w: float, h: float, title: str, sub: str | None = None,
              *, title_size: float = 12, sub_size: float = 9.4, fill: str = WHITE,
              line: str = LINE, align=PP_ALIGN.LEFT, title_color: str = INK,
              code: bool = False):
    add_shape(slide, x, y, w, h, fill=fill, line=line, radius=0.07)
    paras = [{"text": title, "size": title_size, "bold": True, "color": title_color,
              "align": align, "font": FONT_CODE if code else FONT_CN}]
    if sub:
        paras.append({"text": sub, "size": sub_size, "color": MUTED, "align": align})
    add_text(slide, x + 0.12, y + 0.045, w - 0.24, h - 0.09, paras, anchor=MSO_ANCHOR.MIDDLE)


# layer 1
layer_label(1.62, 0.86, "01", "体验层")
items1 = [("对话", "OpenUI composer"), ("数据工作区", "图表 / 表格 / 来源"), ("关系图谱", "/graph 全屏画布"), ("多会话", "历史 / 导出")]
for j, (t, s) in enumerate(items1):
    w = (CONT_W - 3 * 0.1) / 4
    component(CONT_X + j * (w + 0.1), 1.62, w, 0.86, t, s)
# layer 2
layer_label(2.58, 0.76, "02", "智能体层", fill=INK_SOFT)
add_shape(slide, CONT_X, 2.58, CONT_W, 0.76, fill=WHITE, line=LINE, radius=0.07)
add_text(slide, CONT_X + 0.16, 2.63, CONT_W - 0.32, 0.66,
         [{"runs": [
             ("运行时  ", {"size": 10.2, "bold": True, "color": TEAL}),
             ("lc_agent（默认） / agent_v4（手写兜底）   ", {"size": 11.4, "color": INK, "bold": True}),
             ("状态流  ", {"size": 10.2, "bold": True, "color": TEAL}),
             ("SSE   ", {"size": 11.0, "color": INK}),
             ("结果对象  ", {"size": 10.2, "bold": True, "color": TEAL}),
             ("AnswerAdapter → AgentResult.blocks → OpenUI", {"size": 10.8, "color": INK, "font": "Aptos"}),
         ]},
          {"text": "角色：boss / sales / admin / rd     问题理解 · 工具预取 · 并行调用 · 失败兜底",
           "size": 9.4, "color": MUTED, "before": 2}], anchor=MSO_ANCHOR.MIDDLE)
# layer 3
layer_label(3.44, 0.90, "03", "工具层")
w3 = (CONT_W - 0.12) / 2
component(CONT_X, 3.44, w3, 0.90, "Agent MCP  ·  8765", "13 个工具 · X-Role / X-Employee-Id · 本地 Web 调用", title_size=12.5)
component(CONT_X + w3 + 0.12, 3.44, w3, 0.90, "V5 数据 MCP  ·  8771", "19 个工具 · X-V5-Token · HMAC 委托 → 权限包", title_size=12.5)
# layer 4
layer_label(4.44, 0.90, "04", "检索层")
items4 = [
    ("docs_v5", "向量 / BM25 / 字面 → RRF"),
    ("graph_v5", "实体 / 关系 / 本体"),
    ("metrics_v5", "指标口径 / 语义查询"),
    ("tables_v5", "只读表 / 行级过滤"),
    ("judgment_v5", "核对 / 对照 / 评估"),
]
for j, (t, s) in enumerate(items4):
    w = (CONT_W - 4 * 0.1) / 5
    component(CONT_X + j * (w + 0.1), 4.44, w, 0.90, t, s, title_size=11.4, sub_size=9.1, code=True)
# layer 5
layer_label(5.44, 0.74, "05", "数据层", fill=TEAL_DARK)
items5 = [
    ("PostgreSQL v5", "68 张业务表 · 4,145 个文档块 · 权限表"),
    ("Kùzu 图", "20,514 节点 · 45,102 条边 · 本体 v1.2"),
    ("bge-m3 / 本地模型", "向量查询 · GPU / CPU 可切换"),
]
for j, (t, s) in enumerate(items5):
    w = (CONT_W - 2 * 0.1) / 3
    component(CONT_X + j * (w + 0.1), 5.44, w, 0.74, t, s, title_size=13.0, sub_size=9.5)
# governance strip
add_shape(slide, 0.6, 6.34, 12.13, 0.43, fill=INK, line=None, radius=0.1)
add_text(slide, 0.78, 6.34, 11.8, 0.43,
         [{"runs": [
             ("身份与权限贯穿全链路  ", {"size": 10.6, "bold": True, "color": TEAL_LIGHT}),
             ("登录 token → 角色 / employeeId → X-Role / X-Employee-Id → 工具侧过滤 → 证据与来源",
              {"size": 10.8, "color": WHITE}),
         ]}], anchor=MSO_ANCHOR.MIDDLE)
add_footer(slide, 3)
add_notes(slide, "这一页把整体结构一次讲清楚。五层从下到上分别是数据层、检索层、工具层、智能体层和体验层。"
                 "关键在于：每层有稳定职责，不是一个大而全的脚本。数据层同时有 PostgreSQL 的关系数据、文档块和图库；检索层做不同问题的取数；工具层把取数包装成可调用工具；智能体层负责选路、工具调用与答案对象；体验层只负责把对象渲染成可操作界面。"
                 "底部黑色条是贯穿的权限链路：登录身份转成请求头，每一次工具调用都做过滤。")


# ============================================================
# 04 — one question, end to end
# ============================================================
slide = new_slide()
add_header(slide, 3, "问答链路", "一个问题的完整路径：从自然语言到可追溯结果",
           "以“2026 Q3 各产品线营收”为例：模型负责选路，数字来自工具，结构由适配器固定。")
# example strip
add_shape(slide, 0.6, 1.56, 12.13, 0.54, fill=WHITE, line=LINE, radius=0.12)
pill(slide, 0.76, 1.68, 0.88, 0.29, "演示问题", fill=TEAL, size=9.3)
add_text(slide, 1.82, 1.62, 7.4, 0.38,
         [{"text": "“2026 Q3 各产品线营收”", "size": 14.2, "bold": True, "color": INK}])
add_text(slide, 9.2, 1.67, 3.3, 0.26,
         [{"text": "boss 账号  ·  真实服务 2026-12-19", "size": 9.7, "color": MUTED, "align": PP_ALIGN.RIGHT}])

steps = [
    ("01", "提问", ["在 Web 输入问题", "SSE 先回状态：正在核对口径", "不暴露模型思考过程"]),
    ("02", "选路", ["lc_agent 主，agent_v4 兜底", "读取角色与上下文", "调用 ask(metric, role, …)"]),
    ("03", "取数", ["MCP → metrics_v5", "套指标口径 + 权限条件", "PG 上计算 → rows / source"]),
    ("04", "组装", ["EvidenceCollector 收证据", "AnswerAdapter → blocks", "数字来自工具，不让模型编"]),
    ("05", "呈现", ["数字卡 / 图表 / 表格", "来源 chip 打开引用", "工作区 / 导出 / 继续追问"]),
]
for i, (num, head, lines) in enumerate(steps):
    x = 0.6 + i * 2.465
    w = 2.26
    add_shape(slide, x, 2.36, w, 1.92, fill=WHITE, line=LINE, radius=0.06)
    add_text(slide, x + 0.16, 2.48, 0.5, 0.22,
             [{"text": num, "size": 9.8, "bold": True, "color": TEAL, "font": "Aptos"}])
    add_text(slide, x + 0.16, 2.73, w - 0.3, 0.32,
             [{"text": head, "size": 15.5, "bold": True, "color": INK}])
    add_text(slide, x + 0.16, 3.13, w - 0.30, 1.05,
             [{"text": t, "size": 9.8, "color": INK_SOFT, "after": 1.8, "line_spacing": 1.02} for t in lines])
    if i < 4:
        add_shape(slide, x + w + 0.035, 3.22, 0.13, 0.20, fill=TEAL_LIGHT, line=None,
                  kind=MSO_SHAPE.RIGHT_ARROW)

design_cards = [
    ("数字有出处", "EvidenceCollector 把工具调用、参数与来源记录进证据链；answer_adapter 只做确定性映射。"),
    ("格式有适配", "AgentResult.blocks → OpenUI Lang；数据、图谱、来源三类视图共用同一对象模型，解析失败回退 AnswerView。"),
    ("失败有退路", "LC agent 默认，agent_v4 手写兜底；工具具备超时、限流、熔断；明确的权限拒绝不会被重试或改写成“没有数据”。"),
]
for i, (head, body) in enumerate(design_cards):
    x = 0.6 + i * 4.08
    add_shape(slide, x, 4.55, 3.96, 1.50, fill=WHITE, line=LINE, radius=0.06)
    add_shape(slide, x + 0.18, 4.71, 0.36, 0.055, fill=TEAL, line=None, radius=0.0)
    add_text(slide, x + 0.18, 4.84, 3.58, 0.3,
             [{"text": head, "size": 13.0, "bold": True, "color": INK}])
    add_text(slide, x + 0.18, 5.20, 3.60, 0.72,
             [{"text": body, "size": 10.6, "color": INK_SOFT, "line_spacing": 1.05}])

add_text(slide, 0.62, 6.35, 12.1, 0.36,
         [{"runs": [
             ("结果对象  ", {"size": 10.3, "bold": True, "color": TEAL}),
             ("答案、数据与证据来自同一份结构化结果；Web、导出和后续追问都读它。", {"size": 11.1, "color": INK}),
         ]}])
add_text(slide, 0.62, 6.77, 12.1, 0.2,
         [{"text": "工具调用由服务端选路；前端只负责渲染对象，不决定权限、也不重算数字。",
           "size": 9.3, "color": MUTED}])
add_footer(slide, 4)
add_notes(slide, "这一页用真实问题走一遍链路。体验层提交问题，SSE 先推状态，智能体选工具并传入角色；工具层在数据上取数，EvidenceCollector 收集证据，AnswerAdapter 把结果变成前端能认识的 blocks。"
                 "重点是三个设计：数字有出处、格式有适配、失败有退路。模型只是选路和表达，数字与证据来自工具；权限拒绝也不会被伪装成业务上没有数据。")


# ============================================================
# 05 — data foundation
# ============================================================
slide = new_slide()
add_header(slide, 4, "数据底座", "数据底座：三套视图，同一批源数据",
           "源数据进得来、结果可重建；数据与派生件已经随仓库一起交付。")

data_cards = [
    ("01 / 关系表", "PostgreSQL v5", "68 张业务表", [
        "字段、外键、索引统一成一版 schema",
        "4,145 个文档块：向量 + FTS + permission",
        "v5_permission_* 权限中间表",
        "可被只读 SQL 与结构化工具查询",
    ]),
    ("02 / 文档语料", "切块与检索底座", "17 个处理阶段", [
        "Markdown / PDF / Office / 日志 → 切块",
        "PDF OCR 兜底；块保留标题、行号、日期与实体",
        "向量 + 关键词 + 字面，三路可检索",
        "permission 跟块走，可按账号与范围过滤",
    ]),
    ("03 / 图谱", "Kùzu 图库", "20,514 节点 · 45,102 条边", [
        "40 类节点 / 58 类关系，本体 v1.2",
        "实体注册表、别名与候选实体分层",
        "全量建图 + 增量同步两条路径",
        "图谱页与工具共用同一张图",
    ]),
]
for i, (eyebrow, title, highlight, bullets) in enumerate(data_cards):
    x = 0.6 + i * 4.10
    add_shape(slide, x, 1.68, 3.98, 3.84, fill=WHITE, line=LINE, radius=0.055)
    add_shape(slide, x + 0.22, 1.90, 0.42, 0.055, fill=TEAL, line=None, radius=0.0)
    add_text(slide, x + 0.22, 2.03, 3.3, 0.23,
             [{"text": eyebrow, "size": 9.7, "bold": True, "color": TEAL}])
    add_text(slide, x + 0.22, 2.30, 3.55, 0.34,
             [{"text": title, "size": 18.0, "bold": True, "color": INK}])
    add_text(slide, x + 0.22, 2.74, 3.55, 0.38,
             [{"text": highlight, "size": 16.6, "bold": True, "color": TEAL}])
    add_text(slide, x + 0.22, 3.32, 3.58, 1.75,
             [{"text": "•  " + b, "size": 10.7, "color": INK_SOFT, "after": 2.6, "line_spacing": 1.03}
              for b in bullets])
    add_text(slide, x + 0.22, 5.08, 3.55, 0.2,
             [{"text": "已入库 / 可查询", "size": 9.0, "color": MUTED}])

add_text(slide, 0.62, 5.72, 9.2, 0.25,
         [{"text": "可复制交付：不是一份本地结果，而是可重建的数据包", "size": 11.4, "bold": True, "color": INK}])
add_text(slide, 9.5, 5.72, 3.2, 0.25,
         [{"text": "docs/数据与恢复说明.md", "size": 9.0, "color": MUTED, "align": PP_ALIGN.RIGHT,
           "font": FONT_CODE}])
steps = ["源数据 + chunks + schema + PG dump + LFS 图", "git clone / git lfs pull", "pg_restore -d v5 …",
         ".env + npm install", "启动 / 验证"]
for i, t in enumerate(steps):
    x = 0.6 + i * 2.455
    add_shape(slide, x, 6.03, 2.28, 0.56, fill=WHITE, line=LINE, radius=0.10)
    add_text(slide, x + 0.1, 6.03, 2.08, 0.56,
             [{"text": t, "size": 9.1, "color": INK_SOFT, "align": PP_ALIGN.CENTER}], anchor=MSO_ANCHOR.MIDDLE)
    if i < 4:
        add_shape(slide, x + 2.30, 6.22, 0.12, 0.16, fill=TEAL_LIGHT, line=None, kind=MSO_SHAPE.RIGHT_ARROW)
add_text(slide, 0.62, 6.74, 12.1, 0.2,
         [{"text": "不是只有截图：源数据、派生件、schema、数据库 dump 和图都已入库；按说明可以换一台机器恢复。",
           "size": 9.2, "color": MUTED}])
add_footer(slide, 5)
add_notes(slide, "数据底座做了三件事：把业务数据变成 PostgreSQL 里可查询的表，把文档做成带权限标签的 chunk 语料，把实体和关系做成 Kùzu 图。"
                 "这三套视图来自同一批数据，服务同一套工具与权限。底部强调交付：数据和派生件随仓库交付，换机器按说明恢复；也可以重跑 17 个阶段。")


# ============================================================
# 06 — tools
# ============================================================
slide = new_slide()
add_header(slide, 5, "工具层", "工具层：每类问题，都有专门的把手",
           "两条 MCP 入口、同一套检索与权限边界：Agent MCP 8765（13 个工具） + V5 数据 MCP 8771（19 个工具）。")

tool_cards = [
    ("文档检索", "search_docs  ·  v5_search",
     "向量 + BM25 + 字面三路召回，RRF 融合，同文档配额；按需精排；返回带行号、来源与权限过滤的块。"),
    ("图谱关系", "ask_kg  ·  profile  ·  compare  ·  resolve_entity",
     "实体消歧、一跳档案、跨实体对照、受控多跳（link_query）与语义指标（semantic_query）；按图谱标签与本人范围过滤。"),
    ("表格明细", "find_rows  ·  aggregate  ·  v5_sql",
     "等值筛选、计数、求和、均值、分组聚合；通用 SQL 只读且有表白名单；敏感表会拒查并指引到结构化工具。"),
    ("经营指标", "ask  ·  semantic_query",
     "按“指标 + 维度 + 期间 + 过滤”返回数据；自带表格、图表、合计与来源；角色门禁与销售本人指标沿用统一口径。"),
    ("核对与判断", "verify  ·  assess",
     "从一句说法中提取数字和单位，用表列聚合或指标重算；也可以取单实体的可计算维度，只给事实，不替用户下结论。"),
    ("增量入口", "v5_inbox_add  ·  ingest_jobs",
     "文件或对话进入队列后自动切块、向量化、建关键词索引；原始消息留档，候选实体不直接进图，需累计证据或人工确认。"),
]
for i, (head, code, body) in enumerate(tool_cards):
    col, row = i % 3, i // 3
    x = 0.6 + col * 4.10
    y = 1.68 + row * 2.02
    add_shape(slide, x, y, 3.98, 1.86, fill=WHITE, line=LINE, radius=0.06)
    add_text(slide, x + 0.20, y + 0.15, 3.58, 0.31,
             [{"text": head, "size": 15.0, "bold": True, "color": INK}])
    add_text(slide, x + 0.20, y + 0.50, 3.60, 0.24,
             [{"text": code, "size": 8.7, "bold": True, "color": TEAL, "font": FONT_CODE}])
    add_text(slide, x + 0.20, y + 0.80, 3.58, 0.92,
             [{"text": body, "size": 10.4, "color": INK_SOFT, "line_spacing": 1.04}])

add_shape(slide, 0.6, 5.86, 12.13, 0.62, fill=INK, line=None, radius=0.09)
add_text(slide, 0.78, 5.86, 11.8, 0.62,
         [{"runs": [
             ("权限不是写在提示词里：", {"size": 11.3, "bold": True, "color": TEAL_LIGHT}),
             ("通用 SQL 遇到行级 / 字段级受控表会被挡住，必须改走会应用过滤规则的结构化工具；拒绝原因明确返回。",
              {"size": 11.3, "color": WHITE}),
         ]}], anchor=MSO_ANCHOR.MIDDLE)
add_footer(slide, 6)
add_notes(slide, "这页按问题类型介绍工具链。文档检索是混合召回，图谱关系有实体消歧和多跳，表格有 find_rows 和 aggregate，指标走 ask 与 semantic_query，核对判断有 verify 与 assess，增量任务有 inbox 队列。"
                 "强调设计取舍：不做万能 SQL 放开所有权限，敏感表在 SQL 层拒查并引导到会过滤的结构化工具。最后一页会展开讲判断类工具，这里先让大家看到它属于同一套工具层。")


# ============================================================
# 07 — permissions
# ============================================================
slide = new_slide()
add_header(slide, 6, "权限与身份", "权限：把可见范围做进每一次取数",
           "同一问题，不同账号，看到不同的数据；拒绝有明确原因，不伪装成“没有数据”。")

perm_cards = [
    ("角色级：4 个角色，4 套边界",
     "boss 全部业务表；admin 14 张组织/财务表；rd 37 张研发表且合同金额脱敏；sales 5 张表且按本人过滤。文档按 permission，图谱按标签与字段脱敏。"),
    ("个人销售：账号绑定到员工",
     "app_user + PBKDF2 登录 → employeeId → X-Employee-Id。表格按本人合同 / 客户 / 订单 / 回款过滤；文档、图谱、指标沿用同一个本人范围。"),
    ("权限包：最新数据入口共用一套边界",
     "v5_permission_* 通过 actor 动态覆盖角色卡；v5_sql 对行级 / 脱敏表禁查；V5 数据 MCP 用 X-V5-User / X-V5-Timestamp / HMAC 委托验签取 uid。"),
]
for i, (head, body) in enumerate(perm_cards):
    y = 1.66 + i * 1.54
    add_shape(slide, 0.6, y, 8.35, 1.40, fill=WHITE, line=LINE, radius=0.06)
    add_text(slide, 0.82, y + 0.16, 7.9, 0.30,
             [{"text": head, "size": 14.3, "bold": True, "color": INK}])
    add_text(slide, 0.82, y + 0.54, 7.92, 0.76,
             [{"text": body, "size": 11.2, "color": INK_SOFT, "line_spacing": 1.08}])

add_line(slide, 0.62, 6.30, 8.95, 6.30, color=LINE, width=0.6)
add_text(slide, 0.62, 6.40, 8.35, 0.42,
         [{"runs": [
             ("原则：", {"size": 10.5, "bold": True, "color": TEAL}),
             ("登录只拿身份，权限每次在服务端计算；前端不决定可见范围，模型也不能绕过。", {"size": 10.5, "color": INK_SOFT}),
         ]}])

add_picture_fit(slide, ASSETS / "08-sales-workbench.png", 9.22, 1.58, 3.5, 4.93)
add_text(slide, 9.22, 6.59, 3.5, 0.34,
         [{"text": "真实服务：sales_0096 登录后，工作区仅显示本人经营金额（万元）。",
           "size": 8.7, "color": MUTED, "line_spacing": 1.02}])
add_footer(slide, 7)
add_notes(slide, "权限是这套系统能被企业使用的关键。这一页分三层：第一层是角色级表白名单、文档和图谱权限以及字段脱敏；第二层是个人销售账号，登录后绑定 employeeId，表格、文档、图谱、指标都按本人范围过滤；第三层是最新数据入口的权限包和 HMAC 委托身份。"
                 "右边是 sales_0096 的真实返回，工作区只显示朱洋本人经营金额，不是管理员视角。强调前端遮挡不算权限，权限是在服务端每一次取数时计算的。")


# ============================================================
# 08 — experience layer
# ============================================================
slide = new_slide()
add_header(slide, 7, "体验层", "答案不是一段文字，而是一块可以操作的结果",
           "同一个问答对象在前端变成数字卡、图表、表格与来源；渲染失败也有回退路径。")
add_picture_fit(slide, ASSETS / "05-mock-revenue.png", 0.55, 1.60, 8.64, 4.86)
add_text(slide, 0.58, 6.52, 8.55, 0.34,
         [{"text": "界面示例：离线 mock 数据，与真实 API 共用同一套组件和交互（2026-12-19）。",
           "size": 8.7, "color": MUTED}])

exp_blocks = [
    ("01", "首屏", "四角色登录；建议问题一键发起；对话历史按用户隔离。"),
    ("02", "回答对象", "headline + 数字卡 + 图表 / 表格 + 引用 chips；不是五段式长文。"),
    ("03", "数据工作区", "数据 / 图谱 / 来源三 tab；图表点击联动筛选；可拖宽、可导出。"),
    ("04", "渲染机制", "blocks → OpenUI Lang，流式渲染；解析失败回退本地 AnswerView。"),
]
for i, (num, head, body) in enumerate(exp_blocks):
    y = 1.64 + i * 1.23
    add_text(slide, 9.38, y, 0.4, 0.22,
             [{"text": num, "size": 9.0, "bold": True, "color": TEAL, "font": "Aptos"}])
    add_text(slide, 9.38, y + 0.20, 3.3, 0.31,
             [{"text": head, "size": 13.0, "bold": True, "color": INK}])
    add_text(slide, 9.38, y + 0.56, 3.28, 0.60,
             [{"text": body, "size": 10.6, "color": INK_SOFT, "line_spacing": 1.05}])
add_footer(slide, 8)
add_notes(slide, "这一页是体验层。界面不是只把回答吐出来，而是把结果拆成可操作的对象：标题结论、数字卡、图表、表格和引用。右边是数据、图谱、来源三个工作区 tab，图表点击会联动筛选，还可以导出。"
                 "注意截图标注：这是离线 mock 数据的界面示例，和真实 API 共用同一套组件与交互；真实服务页面在前后页分别展示了工作区和图谱。前端通过 OpenUI 流式渲染，解析失败会回退到本地 AnswerView，体验不会因为渲染异常而白屏。")


# ============================================================
# 09 — graph page
# ============================================================
slide = new_slide()
add_header(slide, 8, "图谱交互", "把“谁和谁有关”变成可探索的画布",
           "搜索一个实体就能展开关系网络；筛选、跳数、布局和详情都在一个页面里。")
add_picture_fit(slide, ASSETS / "04-graph.png", 0.55, 1.60, 8.52, 4.79)
add_text(slide, 0.58, 6.46, 8.5, 0.32,
         [{"text": "真实服务：127.0.0.1:5173/graph，boss 账号，中心实体“字节跳动”，自动 2 跳（2026-12-19）。",
           "size": 8.7, "color": MUTED}])

graph_blocks = [
    ("搜索即定位", "输入中心实体，聚焦与相邻关系；节点属性和类型在右侧展开。"),
    ("视图可调", "按类型筛选、1 / 2 / 3 跳、自动 / 径向、力导向 / 环形，一屏切换。"),
    ("不是静态图", "Kuzu 图查询 + 实体解析；仍经过角色标签、字段脱敏与销售本人范围。"),
]
for i, (head, body) in enumerate(graph_blocks):
    y = 1.69 + i * 1.49
    add_text(slide, 9.35, y, 0.35, 0.24,
             [{"text": f"0{i + 1}", "size": 9.0, "bold": True, "color": TEAL, "font": "Aptos"}])
    add_text(slide, 9.35, y + 0.23, 3.34, 0.32,
             [{"text": head, "size": 13.1, "bold": True, "color": INK}])
    add_text(slide, 9.35, y + 0.61, 3.30, 0.72,
             [{"text": body, "size": 10.9, "color": INK_SOFT, "line_spacing": 1.06}])

add_shape(slide, 9.35, 5.88, 3.30, 0.58, fill=MINT, line=None, radius=0.12)
add_text(slide, 9.47, 5.88, 3.07, 0.58,
         [{"text": "同一张图，也能被 profile / compare 等工具调用。", "size": 9.9, "bold": True, "color": TEAL_DARK}],
         anchor=MSO_ANCHOR.MIDDLE)
add_footer(slide, 9)
add_notes(slide, "图谱页是真实服务截图，不是静态概念图。左上搜索实体后就能聚焦关系、看节点属性；左侧可以按类型筛选，顶部能切 1 到 3 跳和布局。"
                 "它背后的数据来自 Kùzu 图库，和智能体工具共用图谱服务；所以同一张图既能可视化探索，也能被 profile、compare、link_query 等工具调用。权限同样贯穿，不是换成图就能绕过去。")


# ============================================================
# 10 — judgment tools
# ============================================================
slide = new_slide()
add_header(slide, 9, "判断类工具", "从“给答案”到“能核对答案”",
           "P3 把一句话里的数字、实体和维度，重新接回表格与图谱；只给事实，不替用户下结论。")

judgment_cards = [
    ("verify", "说法核对", "从说法里取数字与单位，用表列聚合或指标重算；返回 ok / 差值 / 来源。权限拒绝不会被当成 false。"),
    ("profile", "实体档案", "一个实体的一跳关系，按合同、项目、人员、任务等类别分组，作为比较的事实底稿。"),
    ("compare", "同维度对照", "多个实体按同一维度、同一列定义对齐；并列给出每个实体的值，不做赢家通吃式结论。"),
    ("assess", "可计算维度", "对一个实体跨表取可计算维度；只返回事实与口径，不自动替用户下判断。"),
]
for i, (code, label, body) in enumerate(judgment_cards):
    col, row = i % 2, i // 2
    x = 0.6 + col * 6.18
    y = 1.68 + row * 1.63
    add_shape(slide, x, y, 5.96, 1.43, fill=WHITE, line=LINE, radius=0.06)
    add_text(slide, x + 0.22, y + 0.17, 5.5, 0.32,
             [{"runs": [(code, {"size": 16.0, "bold": True, "color": TEAL, "font": FONT_CODE}),
                         ("   " + label, {"size": 14.2, "bold": True, "color": INK})]}])
    add_text(slide, x + 0.22, y + 0.61, 5.48, 0.68,
             [{"text": body, "size": 11.2, "color": INK_SOFT, "line_spacing": 1.05}])

# a worked verification example
add_shape(slide, 0.6, 4.94, 12.13, 1.02, fill=WHITE, line=LINE, radius=0.07)
pill(slide, 0.80, 5.13, 1.00, 0.31, "核对例子", fill=TEAL, size=9.4)
add_text(slide, 1.98, 5.02, 10.55, 0.82,
         [{"runs": [
             ("说法：", {"size": 10.6, "bold": True, "color": TEAL}),
             ("“2026 Q3 营收 4,964.5 万元”", {"size": 12.0, "bold": True, "color": INK}),
             ("    →    抽数字 / 单位    →    按指标或表列重算    →    比较容差    →    ok / 差值 + 证据",
              {"size": 10.5, "color": INK_SOFT}),
         ]}], anchor=MSO_ANCHOR.MIDDLE)

add_shape(slide, 0.6, 6.14, 12.13, 0.54, fill=MINT, line=None, radius=0.1)
add_text(slide, 0.78, 6.14, 11.8, 0.54,
         [{"runs": [
             ("配套实体与多跳工具  ", {"size": 10.3, "bold": True, "color": TEAL_DARK}),
             ("semantic_query（指标 + 维度 + 期间） · link_query（受控多跳） · resolve_entity（实体消歧）",
              {"size": 10.4, "color": INK}),
         ]}], anchor=MSO_ANCHOR.MIDDLE)
add_text(slide, 0.62, 6.78, 12.1, 0.2,
         [{"text": "判断的前提是可核对：说法、别名、实体、同义词先行；能算的才算，算不了就明确说。",
           "size": 9.2, "color": MUTED}])
add_footer(slide, 10)
add_notes(slide, "P3 是最近一轮最关键的增量：工具不仅能取数，还能把用户给的一句说法拆成数字和单位，回到表或指标上重算并比对；profile 提供实体档案，compare 做同维度对照，assess 取可计算维度。"
                 "强调边界：这些工具只给事实和差值，不替用户下结论；权限拒绝会明确返回，不会被误当成 false。下面还有语义查询、受控多跳和实体消歧工具，补足复杂关系问题。")


# ============================================================
# 11 — latest delivery
# ============================================================
slide = new_slide()
add_header(slide, 10, "交付形态", "最新版：可复制、可运行、可接通 Yuxi",
           "代码基线 main@86a723d（2026-12-19）；本机当天已按最新版恢复数据并启动服务。")

delivery_cards = [
    ("01", "仓库即数据包", [
        "379 个源文件 + chunks / schema / dict",
        "PostgreSQL dump + Kuzu 图（Git LFS）",
        "docs/数据与恢复说明.md：恢复步骤与 17 阶段重跑",
    ]),
    ("02", "本机即可运行", [
        "数据与权限表已按最新 dump 恢复",
        "bge-m3 在位；.env 模型 / Token / 密钥已配",
        "Yuxi 登录账号重建；健康检查通过",
    ]),
    ("03", "可接通 Yuxi", [
        "Agent MCP 8765：13 tools，服务本地 Web",
        "V5 数据 MCP 8771：19 tools，HMAC + 权限包",
        "platform 分支 seed_v5.py 已备（尚未切分支）",
    ]),
]
for i, (num, head, bullets) in enumerate(delivery_cards):
    x = 0.6 + i * 4.08
    add_shape(slide, x, 1.68, 3.96, 2.73, fill=WHITE, line=LINE, radius=0.06)
    add_text(slide, x + 0.22, 1.84, 0.5, 0.23,
             [{"text": num, "size": 10.3, "bold": True, "color": TEAL, "font": "Aptos"}])
    add_text(slide, x + 0.22, 2.10, 3.55, 0.33,
             [{"text": head, "size": 16.2, "bold": True, "color": INK}])
    add_text(slide, x + 0.22, 2.60, 3.55, 1.55,
             [{"text": "•  " + b, "size": 10.3, "color": INK_SOFT, "after": 3.0, "line_spacing": 1.04}
              for b in bullets])

add_shape(slide, 0.6, 4.63, 12.13, 1.88, fill=INK, line=None, radius=0.07)
add_text(slide, 0.82, 4.78, 8.0, 0.26,
         [{"text": "本机运行栈 · 2026-12-19", "size": 10.5, "bold": True, "color": TEAL_LIGHT}])
add_text(slide, 9.5, 4.78, 3.0, 0.26,
         [{"text": "5 个端口监听中", "size": 9.2, "color": "A7C5BA", "align": PP_ALIGN.RIGHT}])
stack = ["PostgreSQL 5432", "V5 数据 MCP 8771", "Agent MCP 8765", "API 8787", "Web 5173"]
for i, t in enumerate(stack):
    x = 0.80 + i * 2.38
    add_shape(slide, x, 5.14, 2.20, 0.49, fill="1A4B45", line=None, radius=0.15)
    add_text(slide, x + 0.08, 5.14, 2.04, 0.49,
             [{"text": t, "size": 9.8, "bold": True, "color": MINT, "align": PP_ALIGN.CENTER}],
             anchor=MSO_ANCHOR.MIDDLE)
add_text(slide, 0.82, 5.79, 11.5, 0.3,
         [{"text": "API 健康检查通过 · LLM /models 200 · 向量配置 true · 演示账号与权限表已重建",
           "size": 9.7, "color": "C6DED4"}])
add_text(slide, 0.62, 6.69, 12.1, 0.22,
         [{"runs": [
             ("演示账号  ", {"size": 9.2, "bold": True, "color": TEAL}),
             ("342561（老板） · demo_sales（销售） · demo_hr（行政） / Demo12345 · rd 任意非空密码",
              {"size": 9.2, "color": MUTED}),
         ]}])
add_footer(slide, 11)
add_notes(slide, "最新版已经不只是本地代码：源数据、文档块、schema、PG dump 和 LFS 图都在仓库里。这一轮我们按最新 dump 恢复了数据库，重新建了账号，配置了模型、Token 和委托密钥，并启动了五个端口服务。"
                 "同时最新的数据入口 V5 数据 MCP 已经跑起来，它有 19 个工具、HMAC 委托和权限包；Yuxi 平台本身在 platform 分支，需要用 seed_v5.py 灌入，目前还没切分支，这一步已列为下一步。"
                 "现场可以用 342561 / demo_sales / demo_hr，密码 Demo12345 登录演示。")


# ============================================================
# 12 — next steps
# ============================================================
slide = new_slide()
add_header(slide, 11, "下一步", "下一步：把“能回答”推进到“敢引用、可复制”",
           "仍按小阶段推进；每个阶段以可演示、可回滚、可复现为完成标准。")

next_cards = [
    ("01", "统一权限路径", "让旧 agent 与 V5 数据 MCP 共用同一套权限包 / actor；个人账号扩到 admin、rd、boss。验收：同一问题，4 个账号各自只看该看的。"),
    ("02", "判断类工具产品化", "verify 输出统一的核对报告（值、容差、口径、证据）；黄金集补权限拒绝、否定、澄清场景。验收：每条判断都能回源。"),
    ("03", "Yuxi 平台接入", "在 platform 分支运行 seed_v5.py --mcp-token …；挂载 v5-data MCP，配置模型供应商与默认模型。验收：Yuxi 里能问、能引用。"),
    ("04", "交付收口", "一键启动脚本 + 演示问题脚本 + 补齐 bge-reranker-v2-m3 精排模型。验收：换机按恢复说明 30 分钟内可演示。"),
]
for i, (num, head, body) in enumerate(next_cards):
    col, row = i % 2, i // 2
    x = 0.6 + col * 6.18
    y = 1.68 + row * 1.61
    add_shape(slide, x, y, 5.96, 1.43, fill=WHITE, line=LINE, radius=0.06)
    add_text(slide, x + 0.22, y + 0.16, 0.45, 0.23,
             [{"text": num, "size": 10.1, "bold": True, "color": TEAL, "font": "Aptos"}])
    add_text(slide, x + 0.22, y + 0.42, 5.45, 0.31,
             [{"text": head, "size": 14.7, "bold": True, "color": INK}])
    add_text(slide, x + 0.22, y + 0.81, 5.48, 0.55,
             [{"text": body, "size": 10.6, "color": INK_SOFT, "line_spacing": 1.04}])

add_shape(slide, 0.6, 4.94, 12.13, 0.72, fill=INK, line=None, radius=0.08)
add_text(slide, 0.80, 4.94, 11.7, 0.72,
         [{"runs": [
             ("当前待补  ", {"size": 10.2, "bold": True, "color": TEAL_LIGHT}),
             ("bge-reranker-v2-m3 精排权重未下载；Yuxi 平台在 platform 分支，尚未切换。其余主链服务已运行。",
              {"size": 10.2, "color": WHITE}),
         ]}], anchor=MSO_ANCHOR.MIDDLE)
add_text(slide, 0.62, 5.92, 12.1, 0.5,
         [{"text": "接下来的目标不是再加功能，而是把每条结论做扎实。", "size": 20, "bold": True, "color": INK}])
add_text(slide, 0.62, 6.45, 12.1, 0.3,
         [{"text": "从“能回答”到“敢引用”：权限可证明、数字可重算、来源可打开、过程可复现。",
           "size": 11.2, "color": MUTED}])
add_footer(slide, 12)
add_notes(slide, "下一步更聚焦四件事：一是统一权限路径，让旧 agent 和数据 MCP 共用权限包，个人账号覆盖更多角色；二是把判断类工具产品化，形成核对报告和更完整的黄金集；三是接 Yuxi 平台；四是交付收口，补精排模型、一键启动和演示脚本。"
                 "下面也如实列出当前待补：精排权重没下载、platform 分支未切。最后一句是这次汇报的落点：不是再加一个功能，而是把每条结论做扎实。")


# ============================================================
# 13 — closing
# ============================================================
slide = new_slide(dark=True)
add_shape(slide, 8.16, 1.15, 4.55, 5.1, fill="123330", line=None, kind=MSO_SHAPE.OVAL)
cx, cy = 10.52, 3.82
closing_nodes = [(9.45, 2.22, .18), (10.42, 1.65, .13), (11.43, 1.90, .18), (12.03, 2.82, .15),
                 (11.82, 3.95, .19), (11.02, 4.87, .14), (9.98, 4.68, .18), (9.12, 3.83, .15),
                 (9.72, 3.06, .12), (10.83, 2.83, .14), (10.82, 4.06, .13)]
for i, (x, y, r) in enumerate(closing_nodes):
    add_line(slide, cx, cy, x, y, color="20534B", width=0.8)
    if i < len(closing_nodes) - 1:
        nx, ny, _ = closing_nodes[i + 1]
        add_line(slide, x, y, nx, ny, color="1D4943", width=0.75)
for i, (x, y, r) in enumerate(closing_nodes):
    col = TEAL_LIGHT if i % 3 == 0 else ("5CAA99" if i % 3 == 1 else "397E72")
    add_shape(slide, x - r / 2, y - r / 2, r, r, fill=col, line=None, kind=MSO_SHAPE.OVAL)
add_shape(slide, cx - 0.24, cy - 0.24, 0.48, 0.48, fill=TEAL_LIGHT, line=None, kind=MSO_SHAPE.OVAL)

add_text(slide, 0.82, 0.74, 6.5, 0.25,
         [{"text": "V5  /  企业知识图谱 · 知识工作台", "size": 10.5, "bold": True, "color": TEAL_LIGHT, "font": "Aptos"}])
add_text(slide, 0.8, 1.55, 7.7, 1.65,
         [{"text": "把每一条结论，", "size": 42, "bold": True, "color": WHITE},
          {"text": "落回数据里。", "size": 42, "bold": True, "color": TEAL_LIGHT}])
add_line(slide, 0.84, 4.0, 1.42, 4.0, color=TEAL_LIGHT, width=2.0)
add_text(slide, 0.82, 4.26, 7.2, 0.4,
         [{"text": "感谢聆听 · 欢迎提问", "size": 17, "color": MINT}])
add_text(slide, 0.82, 5.22, 7.4, 0.3,
         [{"text": "现场演示  http://127.0.0.1:5173", "size": 12.0, "bold": True, "color": "B8D6CD", "font": "Aptos"}])
add_text(slide, 0.82, 5.63, 7.4, 0.3,
         [{"text": "github.com/wc1345/project-v5  ·  main @ 86a723d", "size": 10.2, "color": "7DB2A6", "font": "Aptos"}])
add_text(slide, 0.82, 6.72, 7.2, 0.25,
         [{"text": "2026.12.21  ·  项目组", "size": 10.2, "color": "6E9B91"}])
add_notes(slide, "收尾只留一句话：把每一条结论，落回数据里。现场可以打开 127.0.0.1:5173 演示，后续围绕权限、核对、Yuxi 接入和小阶段交付继续推进。")


prs.save(OUT)
print(f"Saved {OUT} ({len(prs.slides)} slides)")
