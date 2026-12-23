# -*- coding: utf-8 -*-
"""test_tools.py — S2 工具层契约（4 工具定稿 + Schema 校验 + 闸门）

验收标准：
  1. 越权调用 100% 拦截（类型级 + 行级）；
  2. 非法参数 100% 拒绝（缺参、类型错、越界、未知参数、未知工具）；
  3. HTTP /api/tools/call 角色只认 token，请求体里的 role 不作数。

用法：.\\.venv\\Scripts\\python.exe dsh\\test_tools.py（服务没起时 HTTP 段自动跳过）
"""
import json
import os
import sys
import urllib.error
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("KG_DB", os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "db", "ai_company_v2.db"))
os.environ["KG_LLM_ENABLED"] = "0"

from dsh.kg_tools import DISPATCH, TOOLS, call_tool  # noqa: E402

BASE = os.environ.get("KG_BASE", "http://127.0.0.1:8010")
_passed = _failed = 0


def check(name, ok, detail=""):
    global _passed, _failed
    if ok:
        _passed += 1
        print(f"  ✅ {name}" + (f"  {detail}" if detail else ""))
    else:
        _failed += 1
        print(f"  ❌ {name}  {detail}")


print("\n=== 1. 工具定稿（8 个，Schema 齐全）===")
EXPECT = {"kg_search", "kg_spec_query", "kg_walk", "kg_evidence",
          "kg_enumerate", "kg_text_search", "kg_cite", "kg_answer"}
names = {t["name"] for t in TOOLS}
check("工具清单 = 8 个定稿工具", names == EXPECT, str(sorted(names)))
check("DISPATCH 与清单一致", set(DISPATCH) == EXPECT, str(sorted(DISPATCH)))
for t in TOOLS:
    check(f"{t['name']} 有 inputSchema 与必填项",
          bool(t.get("inputSchema", {}).get("properties"))
          and bool(t["inputSchema"].get("required")))

print("\n=== 2. 非法参数 100% 拒绝 ===")
BAD = [
    ("未知工具", "kg_nope", {"role": "boss"}),
    ("arguments 非对象", "kg_search", None),
    ("缺 role", "kg_search", {"object_type": "customer", "keyword": "字节"}),
    ("role 非法", "kg_search", {"role": "root", "object_type": "customer", "keyword": "字节"}),
    ("缺 object_type", "kg_search", {"role": "sales", "keyword": "字节"}),
    ("缺 keyword", "kg_search", {"role": "sales", "object_type": "customer"}),
    ("keyword 类型错", "kg_search", {"role": "sales", "object_type": "customer", "keyword": 123}),
    ("limit 非整数", "kg_search",
     {"role": "sales", "object_type": "customer", "keyword": "字节", "limit": "10"}),
    ("limit 越界(0)", "kg_search",
     {"role": "sales", "object_type": "customer", "keyword": "字节", "limit": 0}),
    ("未知参数", "kg_search",
     {"role": "sales", "object_type": "customer", "keyword": "字节", "sql": "drop"}),
    ("kg_spec_query 缺 spec", "kg_spec_query", {"role": "sales"}),
    ("kg_spec_query spec 非对象", "kg_spec_query", {"role": "sales", "spec": "contract"}),
    ("kg_walk 缺 object_id", "kg_walk", {"role": "sales", "object_type": "customer"}),
    ("kg_walk max_hops=0", "kg_walk",
     {"role": "sales", "object_type": "customer", "object_id": "CUST-001", "max_hops": 0}),
    ("kg_walk max_hops=5", "kg_walk",
     {"role": "sales", "object_type": "customer", "object_id": "CUST-001", "max_hops": 5}),
    ("kg_evidence 缺 ids", "kg_evidence", {"role": "sales"}),
    ("kg_evidence ids 非数组", "kg_evidence", {"role": "sales", "ids": "CUST-001"}),
    ("kg_evidence ids 元素非字符串", "kg_evidence", {"role": "sales", "ids": [1, 2]}),
    ("kg_evidence limit 越界", "kg_evidence",
     {"role": "sales", "ids": ["CUST-001"], "limit": 999}),
]
rejected = 0
for label, name, args in BAD:
    out = call_tool(name, args)
    if isinstance(out, dict) and out.get("error"):
        rejected += 1
        check(label, True, out["error"][:40])
    else:
        check(label, False, f"竟然放行：{out}")
check(f"非法参数拒绝率 {rejected}/{len(BAD)}", rejected == len(BAD))

print("\n=== 3. 越权调用 100% 拦截 ===")
FORBIDDEN = [
    ("sales", "salary_record"), ("sales", "gpu_pool"), ("sales", "model"),
    ("admin", "contract"), ("admin", "model"), ("rd", "commission"),
    ("rd", "asset"), ("admin", "order"),
]
blocked = total = 0
for role, otype in FORBIDDEN:
    total += 1
    out = call_tool("kg_search", {"role": role, "object_type": otype, "keyword": "x"})
    ok = bool(out.get("error"))
    blocked += ok
    check(f"kg_search {role}×{otype} 拦截", ok, str(out)[:40])

    total += 1
    out = call_tool("kg_spec_query",
                    {"role": role, "spec": {"object_type": otype, "agg": "count"}})
    ok = bool(out.get("error"))
    blocked += ok
    check(f"kg_spec_query {role}×{otype} 拦截", ok, str(out)[:40])

for role, start, start_id, target in [
        ("sales", "customer", "CUST-001", "salary_record"),
        ("admin", "department", "DEP-001", "model"),
        ("rd", "employee", "EMP-0001", "commission")]:
    total += 1
    out = call_tool("kg_walk", {"role": role, "object_type": start,
                                "object_id": start_id, "target_type": target})
    ok = bool(out.get("error"))
    blocked += ok
    check(f"kg_walk {role}→{target} 拦截", ok, str(out)[:40])

total += 1
out = call_tool("kg_evidence", {"role": "sales", "ids": ["SAL-0000001", "MDL-001"]})
ok = out.get("nodes") == []
blocked += ok
check("kg_evidence sales 取敏感/越权节点为空", ok, f"nodes={len(out.get('nodes') or [])}")
check(f"越权拦截率 {blocked}/{total}", blocked == total)

print("\n=== 4. 正常调用可用 ===")
out = call_tool("kg_search", {"role": "sales", "object_type": "customer", "keyword": "字节"})
check("kg_search 命中客户", out.get("count", 0) > 0, f"count={out.get('count')}")
cid = out["items"][0]["id"] if out.get("items") else None

out = call_tool("kg_spec_query",
                {"role": "sales", "spec": {"object_type": "contract", "agg": "count"}})
check("kg_spec_query 合同总数=400",
      out.get("rows") and out["rows"][0]["value"] == 400, str(out)[:60])

out = call_tool("kg_walk", {"role": "sales", "object_type": "customer",
                            "object_id": cid, "target_type": "contract", "limit": 100})
check("kg_walk 客户→合同有路径", out.get("count", 0) > 0, f"count={out.get('count')}")

out = call_tool("kg_evidence", {"role": "sales", "ids": [cid]})
check("kg_evidence 返回节点", len(out.get("nodes") or []) >= 1)

out = call_tool("kg_spec_query",
                {"role": "rd", "spec": {"object_type": "bug", "agg": "count",
                                        "group_by": "severity"}})
check("kg_spec_query 新类型 bug 可用", out.get("count", 0) >= 1)


# ---------------- HTTP ----------------
def http(path, body=None, token=None):
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    req = urllib.request.Request(BASE + path, data=data,
                                 method="POST" if data is not None else "GET")
    req.add_header("Content-Type", "application/json; charset=utf-8")
    if token:
        req.add_header("Authorization", "Bearer " + token)
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.status, json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read().decode("utf-8"))
        except Exception:  # noqa: BLE001
            return e.code, {}


print("\n=== 5. HTTP /api/tools/call ===")
try:
    st, _ = http("/health")
    online = st == 200
except Exception:  # noqa: BLE001
    online = False
if not online:
    print("  ⏭ 服务未启动，跳过 HTTP 段")
else:
    st, _ = http("/api/tools/call", {"name": "kg_search",
                                     "arguments": {"object_type": "customer", "keyword": "字节"}})
    check("未登录 → 401", st == 401, f"实际 {st}")

    pw = {"boss": "Zhiyun@Boss2026", "rd": "Zhiyun@Rd2026",
          "sales": "Zhiyun@Sales2026", "admin": "Zhiyun@Admin2026"}
    st, d = http("/api/auth/login", {"username": "sales", "password": pw["sales"]})
    tok = d.get("token")
    check("sales 登录", bool(tok))

    # 请求体伪造 role=boss + 敏感类型 → 必须按 token 的 sales 拒绝
    st, d = http("/api/tools/call",
                 {"name": "kg_spec_query",
                  "arguments": {"role": "boss",
                                "spec": {"object_type": "salary_record", "agg": "count"}}}, tok)
    check("HTTP 伪造 role 无效（按 token 拒绝）", st == 200 and bool(d.get("error")),
          str(d)[:60])

    st, d = http("/api/tools/call",
                 {"name": "kg_spec_query",
                  "arguments": {"spec": {"object_type": "contract", "agg": "count"}}}, tok)
    check("HTTP 合法调用返回 400 份合同",
          st == 200 and d.get("rows") and d["rows"][0]["value"] == 400, str(d)[:60])
    check("HTTP 返回角色为 token 角色", d.get("role") == "sales", str(d.get("role")))

    st, d = http("/api/tools/call", {"name": "kg_nope", "arguments": {}}, tok)
    check("HTTP 未知工具被拒", st == 200 and bool(d.get("error")), str(d)[:40])

    st, d = http("/api/tools/call", {"name": "kg_search", "arguments": {"keyword": "字节"}}, tok)
    check("HTTP 非法参数被拒", st == 200 and bool(d.get("error")), str(d)[:40])

print(f"\n结果：{_passed}/{_passed + _failed} 通过")
sys.exit(0 if _failed == 0 else 1)
