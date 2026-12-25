# -*- coding: utf-8 -*-
"""真实企业数据脱敏工具：供真实文档切块（4_inbox）与真实域入图共用。

规则：
  - 人员展示名统一脱敏为「姓 + 职位/岗位」（如 蒋总、杜部长、胡部长、余工程师）；
  - 同名同岗位冲突时追加 A/B 序号；
  - 手机号、身份证号、统一社会信用代码在文本中打码；
  - 真实姓名仅用于原始资料解析，不写入派生文本/图谱属性/日志。
"""
from __future__ import annotations

import re
from pathlib import Path

from docx import Document

ROOT = Path(__file__).resolve().parent.parent
REAL_ROOT = ROOT / "真实数据"

MOBILE_RE = re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")
ID_RE = re.compile(r"(?<!\d)\d{17}[\dXx](?!\d)")
CREDIT_RE = re.compile(r"(?<![0-9A-Z])[0-9A-HJ-NPQRTUWXY]{18}(?![0-9A-Z])")

ROLE_SHORT = {
    "总经理": "总",
    "首席科学家": "首席",
    "技术顾问": "顾问",
    "部长": "部长",
    "产品经理": "产品经理",
    "AI应用开发工程师": "工程师",
}


def _normalize_depts(raw: str) -> list[str]:
    parts = [x.strip() for x in re.split(r"[、,，/]", raw or "") if x.strip()]
    out = []
    for p in parts:
        p = p.replace("财务管理部门", "财务部").replace("人事部门", "人事部")
        out.append(p)
    return out or ["总经办"]


def load_real_people(source_root: Path | str | None = None) -> dict:
    """解析真实人员名单与治理角色（返回脱敏后的结构与 raw→脱敏映射）。"""
    source_root = Path(source_root or REAL_ROOT)
    roster = next(source_root.rglob("人员名单.docx"), None)
    if not roster:
        raise FileNotFoundError(f"未找到人员名单：{source_root}")
    doc = Document(roster)
    governance: dict[str, str] = {}
    for p in doc.paragraphs:
        m = re.match(r"^(法人|执行董事|监事)[：:]\s*(\S+)$", p.text.strip())
        if m:
            governance[m.group(1)] = m.group(2)

    rows: list[dict] = []
    for tb in doc.tables:
        if not tb.rows:
            continue
        header = [c.text.strip() for c in tb.rows[0].cells]
        if "姓名" not in header:
            continue
        idx = {k: header.index(k) for k in ("姓名", "部门", "岗位")}
        for tr in tb.rows[1:]:
            cells = [c.text.strip() for c in tr.cells]
            name = cells[idx["姓名"]].strip()
            if not name:
                continue
            rows.append({
                "raw_name": name,
                "dept_raw": cells[idx["部门"]].strip(),
                "depts": _normalize_depts(cells[idx["部门"]]),
                "position": cells[idx["岗位"]].strip(),
            })

    used: dict[str, int] = {}
    for r in rows:
        surname = r["raw_name"][0]
        short = ROLE_SHORT.get(r["position"], r["position"])
        base = f"{surname}{short}"
        used[base] = used.get(base, 0) + 1
    # 第二轮：重名的加 A/B
    seen: dict[str, list[dict]] = {}
    for r in rows:
        surname = r["raw_name"][0]
        base = f"{surname}{ROLE_SHORT.get(r['position'], r['position'])}"
        seen.setdefault(base, []).append(r)
    for base, group in seen.items():
        for i, r in enumerate(group):
            if len(group) > 1:
                r["display_name"] = f"{base}{chr(ord('A') + i)}"
            else:
                r["display_name"] = base

    manager_positions = ("总经理", "部长", "首席科学家", "技术顾问")
    for i, r in enumerate(rows, 1):
        r["uid"] = f"REMP-{i:02d}"
        r["level_band"] = "manager" if any(k in r["position"] for k in manager_positions) else "employee"
        r["is_head"] = bool("部长" in r["position"] or r["position"] == "总经理")
        r["is_supervisor"] = governance.get("监事") == r["raw_name"]
        roles = []
        for role_key in ("法人", "执行董事", "监事"):
            if governance.get(role_key) == r["raw_name"]:
                roles.append(role_key)
        if r["position"] == "总经理":
            roles.append("总经理")
        r["governance_roles"] = roles

    gm = next((r for r in rows if r["position"] == "总经理"), None)
    heads: dict[str, str] = {}
    for r in rows:
        if r["is_head"] and r["position"] != "总经理":
            for d in r["depts"]:
                heads.setdefault(d, r["uid"])
    if gm:
        heads["总经办"] = gm["uid"]

    by_uid = {r["uid"]: r for r in rows}
    for r in rows:
        if r["position"] == "总经理":
            r["manager_uid"] = None
        elif r["is_head"]:
            r["manager_uid"] = gm["uid"] if gm else None
        else:
            r["manager_uid"] = heads.get(r["depts"][0]) or (gm["uid"] if gm else None)

    mapping = {r["raw_name"]: r["display_name"] for r in rows}
    return {
        "people": rows,
        "by_uid": by_uid,
        "governance": governance,
        "gm_uid": gm["uid"] if gm else None,
        "dept_heads": heads,
        "name_map": mapping,
        "source_doc": roster.name,
    }


def sanitize_text(text: str, name_map: dict[str, str] | None = None) -> str:
    """真实文本脱敏：替换真实姓名为脱敏展示名，并打码手机号/证件号/信用代码。"""
    if not text:
        return ""
    if name_map is None:
        try:
            name_map = load_real_people()["name_map"]
        except Exception:  # noqa: BLE001
            name_map = {}
    out = text
    for raw in sorted(name_map, key=len, reverse=True):
        if raw and raw in out:
            out = out.replace(raw, name_map[raw])
    out = MOBILE_RE.sub("***-****-****", out)
    out = ID_RE.sub("******************", out)
    out = CREDIT_RE.sub("******************", out)
    return out


if __name__ == "__main__":
    info = load_real_people()
    for r in info["people"]:
        print(r["uid"], r["display_name"], r["depts"], r["position"], r["level_band"], "| manager:", r["manager_uid"])
    print("governance:", info["governance"], "gm:", info["gm_uid"], "heads:", info["dept_heads"])
