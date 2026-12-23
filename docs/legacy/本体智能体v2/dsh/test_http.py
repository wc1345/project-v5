# -*- coding: utf-8 -*-
"""test_http.py — HTTP 层冒烟测试（需要服务在 8010 运行）

为什么单独有这一套：
    拆 main.py 时，单元层 175 条全绿，但登录挂了 —— 因为 `parse_token` 里用了
    ROLE_CONFIG 而 kg_auth 没导入，异常被 try/except 吞掉，token 永远解析失败。
    只测函数调用的套件抓不到这种「装配错误」，必须有真实 HTTP 的一次端到端。

服务没起时自动跳过（退出码 0），不阻塞离线回归。
"""
import json
import os
import sys
import urllib.error
import urllib.request

BASE = os.environ.get("KG_BASE", "http://127.0.0.1:8010")
PASS, FAIL, SKIP = "✅", "❌", "⏭"
results = []


def check(name, ok, detail=""):
    results.append((name, ok, detail))
    print(f"  {PASS if ok else FAIL} {name}" + ("" if ok else f"   ← {detail}"))


def call(path, body=None, token=None, method=None):
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    req = urllib.request.Request(BASE + path, data=data,
                                 method=method or ("POST" if data is not None else "GET"))
    req.add_header("Content-Type", "application/json; charset=utf-8")
    if token:
        req.add_header("Authorization", "Bearer " + token)
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.status, json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read().decode("utf-8"))
        except Exception:
            return e.code, {}


def main():
    # 服务探活：没起就跳过
    try:
        st, health = call("/health")
        if st != 200:
            raise RuntimeError(f"health {st}")
    except Exception as e:
        print(f"  {SKIP} 服务未启动（{e}），跳过 HTTP 冒烟")
        print("\n结果：0/0 通过（已跳过）")
        return 0

    print("\n=== 1. 健康检查 ===")
    check("/health 返回对象数", health.get("objects", 0) > 100000, str(health))

    print("\n=== 2. 未登录拦截 ===")
    for path, body in [("/api/qa/ask", {"question": "Q3营收"}),
                       ("/api/auth/me", None)]:
        st, _ = call(path, body)
        check(f"未登录 {path} → 401", st == 401, f"实际 {st}")

    print("\n=== 3. 四角色登录 ===")
    PW = {"boss": "Zhiyun@Boss2026", "rd": "Zhiyun@Rd2026",
          "sales": "Zhiyun@Sales2026", "admin": "Zhiyun@Admin2026"}
    tokens = {}
    for role, pw in PW.items():
        st, d = call("/api/auth/login", {"username": role, "password": pw})
        tokens[role] = d.get("token")
        check(f"{role} 登录 + 拿到 token",
              st == 200 and bool(d.get("token")) and d.get("role") == role,
              f"st={st} {str(d)[:60]}")
        # token 必须能被 /me 认出来（拆文件时这里挂过）
        st2, me = call("/api/auth/me", token=tokens[role])
        check(f"{role} token 可被解析（/api/auth/me）",
              st2 == 200 and me.get("role") == role, f"st={st2} {str(me)[:60]}")

    st, _ = call("/api/auth/login", {"username": "boss", "password": "wrong"})
    check("错误密码 → 401", st == 401, f"实际 {st}")

    print("\n=== 4. 问答链路（真实 HTTP）===")
    st, d = call("/api/qa/ask", {"question": "字节跳动", "session_id": "http-smoke"},
                 token=tokens["sales"])
    check("问答 200 且有答案", st == 200 and bool(d.get("answer")), f"st={st}")
    check("角色由 token 裁定（忽略请求体 role）", d.get("role") == "sales", str(d.get("role")))
    check("带可视化载荷", bool(d.get("visualization")), str(d.get("visualization"))[:60])

    # 多轮：同一 session 第二次应带上历史
    st, d2 = call("/api/qa/ask", {"question": "它的合同呢", "session_id": "http-smoke"},
                  token=tokens["sales"])
    check("多轮：第二次 history_used > 0", (d2.get("history_used") or 0) > 0,
          str(d2.get("history_used")))
    check("多轮：代词解析到字节跳动", "字节跳动" in (d2.get("answer") or ""),
          (d2.get("answer") or "")[:40])

    st, _ = call("/api/qa/session", {"session_id": "http-smoke"},
                 token=tokens["sales"], method="DELETE")
    check("DELETE /api/qa/session 可用", st == 200, f"st={st}")

    print("\n=== 5. 越权与图谱 ===")
    st, d = call("/api/qa/ask", {"question": "员工薪资"}, token=tokens["sales"])
    check("sales 问薪资 → 拒绝", bool(d.get("denied")) or d.get("confidence") == 0,
          f"conf={d.get('confidence')}")

    st, g = call("/api/graph/neighbors?type=customer&id=CUST-014", token=tokens["sales"])
    check("关系网 200 且有节点", st == 200 and len(g.get("nodes") or []) > 0, f"st={st}")
    check("节点带中文类型名", all(n.get("type_cn") for n in (g.get("nodes") or [])[:5]))

    print("\n=== 6. 页面与静态资源 ===")
    for path in ("/login", "/ui", "/static/echarts.min.js"):
        try:
            with urllib.request.urlopen(BASE + path, timeout=15) as r:
                check(f"{path} 200", r.status == 200, str(r.status))
        except Exception as e:
            check(f"{path} 200", False, str(e)[:50])

    passed = sum(1 for _, ok, _ in results if ok)
    total = len(results)
    print(f"\n{'=' * 72}\n结果：{passed}/{total} 通过")
    if passed != total:
        print("失败项：")
        for name, ok, detail in results:
            if not ok:
                print(f"  ❌ {name}  {detail}")
    print("=" * 72)
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
