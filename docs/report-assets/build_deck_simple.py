# -*- coding: utf-8 -*-
"""Simplified 8-slide project update for 2026-12-21."""
from __future__ import annotations

from pathlib import Path

from PIL import Image as PILImage
from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_CONNECTOR, MSO_SHAPE
from pptx.enum.text import MSO_ANCHOR, PP_ALIGN
from pptx.oxml.ns import qn
from pptx.util import Inches, Pt
from lxml import etree

ROOT = Path(__file__).resolve().parents[2]
ASSETS = Path(__file__).resolve().parent
OUT = ROOT / "docs" / "V5项目整体进展汇报_2026-12-21_简洁版.pptx"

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
FONT_CN = "Microsoft YaHei"
FONT_CODE = "Consolas"

TOTAL = 8
prs = Presentation()
prs.slide_width = Inches(13.333)
prs.slide_height = Inches(7.5)
BLANK = prs.slide_layouts[6]
prs.core_properties.title = "V5 企业知识图谱与知识工作台 · 项目进展（简洁版）"
prs.core_properties.subject = "2026-12-21 周会汇报 · 简洁版"
prs.core_properties.author = "项目组"


def C(v: str) -> RGBColor:
    return RGBColor.from_string(v)


def set_font(run, size=12, bold=False, color=INK, name=FONT_CN, italic=False):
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


def add_text(slide, x, y, w, h, paras, *, anchor=MSO_ANCHOR.TOP, margins=(0, 0, 0, 0), wrap=True):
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
        runs = spec.get("runs") or [(spec.get("text", ""), {})]
        for text, sty in runs:
            r = p.add_run()
            r.text = text
            set_font(r, size=sty.get("size", spec.get("size", 12)),
                     bold=sty.get("bold", spec.get("bold", False)),
                     color=sty.get("color", spec.get("color", INK)),
                     name=sty.get("font", spec.get("font", FONT_CN)),
                     italic=sty.get("italic", spec.get("italic", False)))
    return box


def add_shape(slide, x, y, w, h, *, fill=None, line=None, line_w=0.75,
              kind=MSO_SHAPE.ROUNDED_RECTANGLE, radius=None):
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


def add_line(slide, x1, y1, x2, y2, color=LINE, width=0.75):
    conn = slide.shapes.add_connector(MSO_CONNECTOR.STRAIGHT, Inches(x1), Inches(y1), Inches(x2), Inches(y2))
    conn.line.color.rgb = C(color)
    conn.line.width = Pt(width)
    return conn


def new_slide(dark=False):
    slide = prs.slides.add_slide(BLANK)
    bg = slide.background.fill
    bg.solid()
    bg.fore_color.rgb = C(INK if dark else PAPER)
    return slide


def add_footer(slide, n):
    add_line(slide, 0.6, 7.08, 12.73, 7.08, color=LINE, width=0.55)
    add_text(slide, 0.6, 7.16, 8.0, 0.2,
             [{"text": "V5 企业知识图谱 · 项目进展汇报   2026.12.21", "size": 8.3, "color": MUTED}])
    add_text(slide, 11.55, 7.16, 1.18, 0.2,
             [{"text": f"{n:02d} / {TOTAL:02d}", "size": 8.3, "color": MUTED, "align": PP_ALIGN.RIGHT}])


def add_header(slide, n, section, title, sub=None):
    add_text(slide, 0.6, 0.38, 7.0, 0.24,
             [{"text": f"{n:02d}  /  {section}", "size": 10, "bold": True, "color": TEAL, "font": "Aptos"}])
    add_text(slide, 0.6, 0.64, 12.1, 0.53,
             [{"text": title, "size": 29, "bold": True, "color": INK}])
    if sub:
        add_text(slide, 0.6, 1.19, 12.1, 0.3,
                 [{"text": sub, "size": 12.8, "color": MUTED}])
    add_shape(slide, 12.12, 0.39, 0.58, 0.27, fill=None, line=LINE, radius=0.5)
    add_text(slide, 12.15, 0.43, 0.52, 0.18,
             [{"text": "V5", "size": 9.8, "bold": True, "color": TEAL, "align": PP_ALIGN.CENTER, "font": "Aptos"}])


def add_notes(slide, text):
    slide.notes_slide.notes_text_frame.text = text


def add_picture_fit(slide, path, x, y, w, h):
    with PILImage.open(path) as im:
        iw, ih = im.size
    sc = min(w / iw, h / ih)
    dw, dh = iw * sc, ih * sc
    px = x + (w - dw) / 2
    py = y + (h - dh) / 2
    add_shape(slide, px - 0.045, py - 0.045, dw + 0.09, dh + 0.09, fill=WHITE, line=LINE, line_w=0.6, radius=0.015)
    slide.shapes.add_picture(str(path), Inches(px), Inches(py), width=Inches(dw), height=Inches(dh))


def pill(slide, x, y, w, h, text, fill=TEAL, color=WHITE, size=9.6, bold=True):
    add_shape(slide, x, y, w, h, fill=fill, line=None, radius=0.5)
    add_text(slide, x + 0.04, y, w - 0.08, h,
             [{"text": text, "size": size, "bold": bold, "color": color, "align": PP_ALIGN.CENTER}],
             anchor=MSO_ANCHOR.MIDDLE)


# ---------- 01 cover ----------
slide = new_slide(dark=True)
add_shape(slide, 7.62, 0.63, 5.7, 6.2, fill="123330", line=None, kind=MSO_SHAPE.OVAL)
cx, cy = 10.58, 3.78
nodes = [(9.20, 2.17, .20), (10.05, 1.37, .14), (11.14, 1.56, .18), (12.08, 2.28, .13),
         (12.40, 3.38, .22), (12.03, 4.38, .14), (11.25, 5.20, .17), (10.15, 5.70, .13),
         (9.16, 5.25, .20), (8.55, 4.35, .13), (8.45, 3.27, .16), (9.10, 2.92, .12),
         (9.82, 2.74, .16), (10.33, 2.83, .12), (9.53, 3.72, .11), (11.14, 2.83, .15),
         (11.46, 3.55, .12), (10.77, 4.48, .17), (9.72, 4.63, .12), (11.76, 3.88, .12)]
edges = [(0, 12), (12, 13), (13, 15), (15, 16), (16, 19), (19, 5), (5, 6), (6, 7), (7, 8), (8, 18),
         (18, 17), (17, 16), (17, 9), (9, 10), (10, 11), (11, 0), (1, 12), (2, 15), (3, 19),
         (4, 16), (4, 5), (10, 14), (14, 12), (14, 17), (13, 4), (18, 9), (8, 10)]
for a, b in edges:
    add_line(slide, nodes[a][0], nodes[a][1], nodes[b][0], nodes[b][1], color="1D4943", width=0.8)
for x, y, r in nodes:
    add_line(slide, cx, cy, x, y, color="20534B", width=0.65)
add_shape(slide, cx - 0.26, cy - 0.26, .52, .52, fill=TEAL_LIGHT, line=None, kind=MSO_SHAPE.OVAL)
for i, (x, y, r) in enumerate(nodes):
    col = TEAL_LIGHT if i % 4 in (0, 1) else ("5CAA99" if i % 4 == 2 else "397E72")
    add_shape(slide, x - r / 2, y - r / 2, r, r, fill=col, line=None, kind=MSO_SHAPE.OVAL)

add_text(slide, 0.82, 0.73, 7.0, 0.28,
         [{"text": "V5  /  项目进展汇报", "size": 11.2, "bold": True, "color": TEAL_LIGHT, "font": "Aptos"}])
add_text(slide, 0.8, 1.35, 7.6, 1.75,
         [{"text": "企业知识图谱", "size": 46, "bold": True, "color": WHITE},
          {"text": "与知识工作台 V5", "size": 46, "bold": True, "color": WHITE}])
add_line(slide, 0.84, 3.40, 1.42, 3.40, color=TEAL_LIGHT, width=2.0)
add_text(slide, 0.82, 3.67, 7.2, 0.45,
         [{"text": "项目整体情况 · 简洁版", "size": 20, "color": MINT}])
add_text(slide, 0.82, 4.36, 7.2, 0.35,
         [{"text": "查得到  ·  答得出  ·  管得住", "size": 19, "bold": True, "color": TEAL_LIGHT}])
add_text(slide, 0.82, 5.72, 7.0, 0.3,
         [{"text": "2026.12.21（周一）  ·  项目组", "size": 13.5, "bold": True, "color": WHITE}])
add_text(slide, 0.82, 6.73, 7.2, 0.24,
         [{"text": "DATA   /   RETRIEVAL   /   AGENT   /   EVIDENCE   /   EXPERIENCE",
           "size": 8.7, "color": "6E9B91", "font": "Aptos"}])
add_text(slide, 10.18, 6.95, 2.42, 0.24,
         [{"text": "main @ 86a723d", "size": 8.8, "color": "7DB2A6", "align": PP_ALIGN.RIGHT, "font": "Aptos"}])
add_notes(slide, "这份简洁版只回答三个问题：做了什么、系统怎么跑、现场能看什么。")


# ---------- 02 what was built ----------
slide = new_slide()
add_header(slide, 1, "项目成果", "这次项目，做出了什么", "一句话：查得到、答得出、管得住。")

outcomes = [
    ("01", "数据接进来了", "业务表、文档和图谱进同一套底座；换一台机器也能恢复。",
     "68 张业务表  ·  4,145 个文档块  ·  20,514 个图谱节点"),
    ("02", "问题能回答了", "文档、关系、表格、指标都能查；答案带图表、表格和来源。",
     "文档检索  ·  图谱  ·  指标  ·  表格  ·  核对"),
    ("03", "权限能管住了", "按角色和本人范围过滤；销售只看自己的客户、合同和回款。",
     "4 类角色  ·  个人销售账号  ·  行级过滤  ·  字段脱敏"),
    ("04", "现场能演示了", "登录、提问、看数据、看关系、查来源、导出，一条演示链路走通。",
     "Web 工作台  ·  图谱页  ·  来源面板  ·  导出"),
]
for i, (num, head, body, tags) in enumerate(outcomes):
    col, row = i % 2, i // 2
    x = 0.6 + col * 6.18
    y = 1.68 + row * 2.02
    add_shape(slide, x, y, 5.96, 1.84, fill=WHITE, line=LINE, radius=0.055)
    add_text(slide, x + 0.26, y + 0.20, 0.46, 0.24,
             [{"text": num, "size": 12.0, "bold": True, "color": TEAL, "font": "Aptos"}])
    add_text(slide, x + 0.80, y + 0.15, 4.9, 0.4,
             [{"text": head, "size": 22.0, "bold": True, "color": INK}])
    add_text(slide, x + 0.26, y + 0.68, 5.42, 0.55,
             [{"text": body, "size": 13.2, "color": INK_SOFT, "line_spacing": 1.05}])
    add_text(slide, x + 0.26, y + 1.40, 5.42, 0.23,
             [{"text": tags, "size": 10.0, "color": MUTED}])

add_text(slide, 0.62, 5.72, 12.1, 0.4,
         [{"runs": [
             ("不是堆功能：", {"size": 14.4, "bold": True, "color": TEAL}),
             ("数据、工具、权限和界面，最后接成了同一条链路。", {"size": 14.4, "color": INK}),
         ]}])
add_text(slide, 0.62, 6.30, 12.1, 0.25,
         [{"text": "接下来两页，看这条链路怎么走、在界面里长什么样。", "size": 10.6, "color": MUTED}])
add_footer(slide, 2)
add_notes(slide, "只讲四件已经交付的东西：数据底座接上了，问题能回答，权限能管住，界面能演示。最后落到一句话：不是堆功能，而是接成一条链路。")


# ---------- 03 simpler architecture ----------
slide = new_slide()
add_header(slide, 2, "系统架构", "系统一眼看懂：四层，一条权限线",
           "问题向下走，答案和依据向上回；每层只做自己的事。")
layers = [
    ("界面", "问答工作台  ·  数据工作区  ·  关系图谱", "OpenUI 渲染  ·  流式返回"),
    ("智能体", "理解问题  →  选择工具  →  组织答案", "lc_agent 为主，agent_v4 兜底"),
    ("工具与知识", "文档检索  ·  图谱查询  ·  表格与指标  ·  核对判断", "Agent MCP 8765  /  数据 MCP 8771"),
    ("数据", "PostgreSQL  ·  Kuzu 图谱  ·  本地 bge-m3", "68 张业务表  ·  4,145 个文档块  ·  20,514 个节点 / 45,102 条边"),
]
for i, (label, main, sub) in enumerate(layers):
    y = 1.67 + i * 1.02
    add_shape(slide, 0.6, y, 1.40, 0.82, fill=[INK, INK_SOFT, TEAL, TEAL_DARK][i], line=None, radius=0.07)
    add_text(slide, 0.64, y, 1.32, 0.82,
             [{"text": label, "size": 13.0, "bold": True, "color": WHITE, "align": PP_ALIGN.CENTER}],
             anchor=MSO_ANCHOR.MIDDLE)
    add_shape(slide, 2.14, y, 10.59, 0.82, fill=WHITE, line=LINE, radius=0.07)
    add_text(slide, 2.38, y + 0.08, 10.05, 0.34,
             [{"text": main, "size": 16.0, "bold": True, "color": INK}])
    add_text(slide, 2.38, y + 0.45, 10.05, 0.27,
             [{"text": sub, "size": 10.7, "color": MUTED}])

add_shape(slide, 0.6, 5.92, 12.13, 0.62, fill=INK, line=None, radius=0.1)
add_text(slide, 0.80, 5.92, 11.7, 0.62,
         [{"runs": [
             ("一条身份与权限线  ", {"size": 11.6, "bold": True, "color": TEAL_LIGHT}),
             ("登录身份 → 角色 / 员工 → 每次取数都过滤 → 答案带来源", {"size": 12.2, "color": WHITE}),
         ]}], anchor=MSO_ANCHOR.MIDDLE)
add_text(slide, 0.62, 6.66, 12.1, 0.24,
         [{"text": "分层的好处：问题换类型，换的是工具；数据、权限和界面不用推倒重来。",
           "size": 9.6, "color": MUTED}])
add_footer(slide, 3)
add_notes(slide, "架构可以只用四层理解：界面、智能体、工具与知识、数据。问题向下走，答案和依据向上回。黑色条是贯穿四层的身份与权限线。")


# ---------- 04 answer screenshot ----------
slide = new_slide()
add_header(slide, 3, "演示一", "一句经营问题，拿到结果和依据",
           "老板视角：2026 Q3 各产品线营收。")
add_picture_fit(slide, ASSETS / "05-mock-revenue.png", 0.55, 1.53, 8.64, 4.86)
add_text(slide, 0.58, 6.46, 8.55, 0.34,
         [{"text": "界面示例：离线 mock 数据，与真实 API 共用同一套组件和交互（2026-12-19）。",
           "size": 8.7, "color": MUTED}])

answer_blocks = [
    ("回答", "结论 + 数字卡 + 图表 / 表格", "一眼看到结果，不用在长文里找数。"),
    ("依据", "来源可以点开，数据在工作区核对", "答案旁边就带着出处和数据。"),
    ("操作", "继续追问、导出、切换到图谱", "结果不是终点，下一步也能接着做。"),
]
for i, (head, main, sub) in enumerate(answer_blocks):
    y = 1.63 + i * 1.57
    add_text(slide, 9.38, y, 3.3, 0.26,
             [{"text": head, "size": 10.8, "bold": True, "color": TEAL}])
    add_text(slide, 9.38, y + 0.32, 3.32, 0.55,
             [{"text": main, "size": 14.2, "bold": True, "color": INK, "line_spacing": 1.05}])
    add_text(slide, 9.38, y + 0.90, 3.32, 0.44,
             [{"text": sub, "size": 11.0, "color": MUTED, "line_spacing": 1.03}])
add_footer(slide, 4)
add_notes(slide, "这一页给老板视角看真实界面示例。不是一段纯文本，结果由结论、数字卡、图表和表格组成，右边有来源，可以点击。截图是离线 mock 数据，页内已标明；它和真实接口共用同一套组件与交互。")


# ---------- 05 graph screenshot ----------
slide = new_slide()
add_header(slide, 4, "演示二", "换个问题，直接看关系",
           "搜索一个实体，就能展开相关合同、项目、回款和人员。")
add_picture_fit(slide, ASSETS / "04-graph.png", 0.55, 1.53, 8.6, 4.86)
add_text(slide, 0.58, 6.46, 8.6, 0.32,
         [{"text": "真实服务：127.0.0.1:5173/graph，boss 账号，中心实体“字节跳动”，自动 2 跳（2026-12-19）。",
           "size": 8.7, "color": MUTED}])

graph_blocks = [
    ("搜索 / 聚焦", "输入中心实体，展开关系网。"),
    ("筛选 / 展开", "按类型筛选，1–3 跳，切换布局。"),
    ("点开查看", "点节点看属性；不是静态图片。"),
]
for i, (head, body) in enumerate(graph_blocks):
    y = 1.68 + i * 1.55
    add_text(slide, 9.36, y, 3.3, 0.28,
             [{"text": head, "size": 11.2, "bold": True, "color": TEAL}])
    add_text(slide, 9.36, y + 0.36, 3.3, 0.72,
             [{"text": body, "size": 15.0, "bold": True, "color": INK, "line_spacing": 1.07}])
add_shape(slide, 9.36, 5.80, 3.28, 0.68, fill=MINT, line=None, radius=0.15)
add_text(slide, 9.50, 5.80, 3.0, 0.68,
         [{"text": "同一张图，也能被智能体的工具查询。", "size": 10.7, "bold": True, "color": TEAL_DARK}],
         anchor=MSO_ANCHOR.MIDDLE)
add_footer(slide, 5)
add_notes(slide, "图谱页是真实服务截图。搜索一个实体就能看到关系网，可以按类型筛选、切跳数和布局，点节点看属性。它不是一张静态图，背后是 Kuzu 图和实体解析；同一张图也能被智能体的工具查询。")


# ---------- 06 permissions ----------
slide = new_slide()
add_header(slide, 5, "权限", "同一句问题，不同账号看到不同的数据",
           "权限在服务端算，不靠前端遮挡。")
perm_blocks = [
    ("角色", "老板 / 销售 / 行政 / 研发：各有表白名单，文档和图谱也按角色过滤。"),
    ("个人", "销售账号绑定员工：只看自己的合同、客户、订单、回款。"),
    ("保护", "合同金额等字段可以脱敏；敏感表不能绕过 SQL 查。"),
]
for i, (tag, body) in enumerate(perm_blocks):
    y = 1.68 + i * 1.30
    add_shape(slide, 0.6, y, 8.05, 1.12, fill=WHITE, line=LINE, radius=0.06)
    pill(slide, 0.82, y + 0.32, 0.80, 0.44, tag, fill=MINT, color=TEAL, size=10.8)
    add_text(slide, 1.82, y + 0.20, 6.55, 0.72,
             [{"text": body, "size": 13.1, "color": INK_SOFT, "line_spacing": 1.06}],
             anchor=MSO_ANCHOR.MIDDLE)
add_text(slide, 0.62, 5.75, 8.0, 0.35,
         [{"runs": [
             ("原则：", {"size": 11.0, "bold": True, "color": TEAL}),
             ("登录只拿身份；每次取数都由服务端判断可见范围。", {"size": 11.0, "color": INK_SOFT}),
         ]}])
add_picture_fit(slide, ASSETS / "08-sales-workbench.png", 9.02, 1.55, 3.65, 4.90)
add_text(slide, 9.02, 6.52, 3.62, 0.34,
         [{"text": "真实截图：sales_0096 登录后，只看本人经营金额。", "size": 8.7, "color": MUTED}])
add_footer(slide, 6)
add_notes(slide, "权限是这套系统能落地的关键。这里只讲三个词：角色、个人、保护。角色控制表白名单和文档图谱范围；个人销售账号绑定员工，只看本人合同客户订单回款；敏感字段可以脱敏，敏感表不能绕过 SQL。右边是 sales_0096 的真实返回。")


# ---------- 07 progress + next ----------
slide = new_slide()
add_header(slide, 6, "进展与下一步", "已经走到哪，接下来做什么",
           "代码基线 main@86a723d（2026-12-19）；本机 5 个服务已运行。")
add_text(slide, 0.62, 1.62, 5.0, 0.26,
         [{"text": "已经完成：按小阶段一路接起来", "size": 11.3, "bold": True, "color": TEAL}])
steps = [
    ("P1", "文档 + 图谱问答", "文档 / 图谱两路证据接通"),
    ("P2", "指标 + 通用表格", "经营问题能直接查到数"),
    ("P2.2c", "角色 + 个人销售权限", "按人、按行、按字段收口"),
    ("P3", "判断类工具 + 最新版", "核对、对照 + 新数据入口"),
]
for i, (tag, head, sub) in enumerate(steps):
    x = 0.6 + i * 3.04
    add_shape(slide, x, 1.98, 2.86, 1.52, fill=WHITE, line=LINE, radius=0.06)
    pill(slide, x + 0.20, 2.12, 0.62 if len(tag) <= 2 else 0.90, 0.27, tag, fill=MINT, color=TEAL, size=9.0)
    add_text(slide, x + 0.20, 2.53, 2.48, 0.55,
             [{"text": head, "size": 15.0, "bold": True, "color": INK, "line_spacing": 1.02}])
    add_text(slide, x + 0.20, 3.12, 2.46, 0.26,
             [{"text": sub, "size": 9.6, "color": MUTED}])

add_text(slide, 0.62, 3.82, 5.0, 0.26,
         [{"text": "接下来：三件事", "size": 11.3, "bold": True, "color": TEAL}])
nexts = [
    ("接 Yuxi", "platform 分支跑 seed_v5.py，接入 MCP。"),
    ("补精排模型", "下载 bge-reranker-v2-m3，补齐检索精排。"),
    ("统一权限 & 打磨工具", "两条入口共用权限；黄金集补拒绝 / 否定 / 澄清。"),
]
for i, (head, body) in enumerate(nexts):
    x = 0.6 + i * 4.08
    add_shape(slide, x, 4.17, 3.96, 1.42, fill=WHITE, line=LINE, radius=0.06)
    add_text(slide, x + 0.22, 4.30, 3.55, 0.32,
             [{"text": head, "size": 15.6, "bold": True, "color": INK}])
    add_text(slide, x + 0.22, 4.70, 3.54, 0.68,
             [{"text": body, "size": 11.4, "color": INK_SOFT, "line_spacing": 1.05}])

add_shape(slide, 0.6, 5.88, 12.13, 0.50, fill=INK, line=None, radius=0.1)
add_text(slide, 0.80, 5.88, 11.7, 0.50,
         [{"text": "本机运行中：Web 5173  ·  API 8787  ·  Agent MCP 8765  ·  数据 MCP 8771  ·  PostgreSQL 5432",
           "size": 10.6, "color": WHITE}], anchor=MSO_ANCHOR.MIDDLE)
add_text(slide, 0.62, 6.60, 12.1, 0.3,
         [{"text": "下一步不是再加功能，而是把每条结论做扎实。", "size": 14.0, "bold": True, "color": TEAL}])
add_footer(slide, 7)
add_notes(slide, "最后简单回顾四个阶段：文档和图谱、指标和表格、角色和个人销售权限、判断类工具加最新版数据交付。接下来三件事：接 Yuxi 平台、补精排模型、统一权限并打磨工具。当前本机五个服务都还开着。")


# ---------- 08 closing ----------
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
add_shape(slide, cx - 0.24, cy - 0.24, .48, .48, fill=TEAL_LIGHT, line=None, kind=MSO_SHAPE.OVAL)

add_text(slide, 0.82, 0.74, 6.5, 0.25,
         [{"text": "V5  /  企业知识图谱 · 知识工作台", "size": 10.5, "bold": True, "color": TEAL_LIGHT, "font": "Aptos"}])
add_text(slide, 0.8, 1.65, 7.7, 1.65,
         [{"text": "把每一条结论，", "size": 42, "bold": True, "color": WHITE},
          {"text": "落回数据里。", "size": 42, "bold": True, "color": TEAL_LIGHT}])
add_line(slide, 0.84, 4.02, 1.42, 4.02, color=TEAL_LIGHT, width=2.0)
add_text(slide, 0.82, 4.30, 7.2, 0.4,
         [{"text": "谢谢 · 欢迎提问", "size": 19, "color": MINT}])
add_text(slide, 0.82, 5.20, 7.4, 0.3,
         [{"text": "现场演示  http://127.0.0.1:5173", "size": 12.0, "bold": True, "color": "B8D6CD", "font": "Aptos"}])
add_text(slide, 0.82, 5.63, 7.4, 0.3,
         [{"text": "github.com/wc1345/project-v5  ·  main @ 86a723d", "size": 10.2, "color": "7DB2A6", "font": "Aptos"}])
add_text(slide, 0.82, 6.72, 7.2, 0.25,
         [{"text": "2026.12.21  ·  项目组", "size": 10.2, "color": "6E9B91"}])
add_notes(slide, "收尾一句话：把每一条结论，落回数据里。现场演示地址是 127.0.0.1:5173。")

prs.save(OUT)
print(f"Saved {OUT} ({len(prs.slides)} slides)")
