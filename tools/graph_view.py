# -*- coding: utf-8 -*-
"""看图用的小服务：本地跑，从 Kùzu 图里取一个实体的邻域，画成网。

    python tools/graph_view.py            # 起在 http://127.0.0.1:8770

只读：打开图文件，不写。Kùzu 没有自带界面，这个页面是给它配的。
"""
import json
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import kuzu

ROOT = Path(__file__).resolve().parent.parent
GRAPH = Path(r"E:\v5_graph\v5.kuzu")
WEB = ROOT / "tools" / "graph_web"
VIS = ROOT / "src_v4" / "web" / "vis-network.min.js"

MAX_NODES = 700

db = kuzu.Database(str(GRAPH), read_only=True)
conn = kuzu.Connection(db)

# ---------- 启动时把「id → (label, 显示名, 属性)」load 进内存 ----------
LABEL_NAMED = {
    "customer": "客户", "contract": "合同", "order": "订单", "invoice": "发票", "receipt": "回款",
    "project": "项目", "task": "任务", "bug": "缺陷", "employee": "员工", "department": "部门",
    "team": "小组", "product": "产品", "product_line": "产品线", "gpu_cluster": "GPU集群",
    "gpu_order": "GPU订单", "hardware_failure": "硬件故障", "api_tenant": "API租户",
    "api_incident": "API事件", "agent_app": "Agent应用", "subscription": "订阅",
    "asset": "资产", "lead": "线索客户", "test_case": "测试用例", "sprint": "迭代",
    "milestone": "里程碑", "acceptance": "验收单", "deploy_record": "发布记录",
    "change_order": "变更单", "competition_intel": "竞品情报", "purchase_request": "采购申请",
    "api_key": "API密钥", "quota_plan": "配额套餐", "model_catalog": "模型目录",
    "model_version": "模型版本", "agent_template": "Agent模板", "dataset": "数据集",
    "experiment": "实验", "training_job": "训练任务", "job_level_system": "职级", "refund": "退款",
}

IDX = {}          # key -> (label, name, props)
REL = []          # (rel_name, from_label, to_label)


def load_index():
    r = conn.execute("CALL show_tables() RETURN *")
    tables = []
    while r.has_next():
        row = r.get_next()
        tables.append((row[1], row[2]))
    node_labels = [n for n, t in tables if t != "REL"]
    rel_names = [n for n, t in tables if t == "REL"]

    for label in node_labels:
        info = conn.execute(f"CALL table_info('{label}') RETURN *")
        cols = []
        while info.has_next():
            cols.append(info.get_next()[1])
        cols = [c for c in cols if c != "_key"]
        disp = [c for c in ("name", "display", "title", "level_name", "model_name", "cluster_id",
                            "project_id", "contract_id", "order_id", "invoice_id", "task_id",
                            "employee_id", "customer_id", "tenant_id", "failure_id", "app_id")
                if c in cols]
        col_sql = ", ".join(["n.`_key`"] + [f"n.`{c}`" for c in disp[:4]])
        res = conn.execute(f"MATCH (n:`{label}`) RETURN {col_sql}")
        while res.has_next():
            row = res.get_next()
            key = row[0]
            name = next((str(v) for v in row[1:] if v), key)
            props = {c: row[i + 1] for i, c in enumerate(disp[:4]) if len(row) > i + 1}
            IDX[key] = (label, name, props)

    for rel in rel_names:
        info = conn.execute(f"CALL show_connection('{rel}') RETURN *")
        while info.has_next():
            row = info.get_next()
            if len(row) >= 2:
                REL.append((rel, row[0], row[1]))
    print(f"索引 {len(IDX)} 个节点，{len(REL)} 种关系")


_neighbor_cache = {}


def neighbors_of(label, key):
    """(label, key) → [(rel, other_label, other_key, 方向)]"""
    ck = (label, key)
    if ck in _neighbor_cache:
        return _neighbor_cache[ck]
    out = []
    for rel, f_label, t_label in REL:
        if f_label == label:
            try:
                r = conn.execute(f"MATCH (a:`{label}` {{`_key`: $k}})-[e:`{rel}`]->(b:`{t_label}`) "
                                 f"RETURN b.`_key`", {"k": key})
                while r.has_next():
                    out.append((rel, t_label, r.get_next()[0], "out"))
            except Exception:
                pass
        if t_label == label:
            try:
                r = conn.execute(f"MATCH (a:`{f_label}`)-[e:`{rel}`]->(b:`{label}` {{`_key`: $k}}) "
                                 f"RETURN a.`_key`", {"k": key})
                while r.has_next():
                    out.append((rel, f_label, r.get_next()[0], "in"))
            except Exception:
                pass
    _neighbor_cache[ck] = out
    return out


def resolve(q):
    """名字或 id → (label, key)"""
    if q in IDX:
        return IDX[q][0], q
    low = q.lower()
    for key, (label, name, props) in IDX.items():
        if name and name.lower() == low:
            return label, key
    for key, (label, name, props) in IDX.items():
        if name and low in name.lower():
            return label, key
    if low in IDX:
        return IDX[low][0], low
    return None, None


def subgraph(q, depth):
    label, key = resolve(q)
    if not label:
        return {"error": f"图里没有 {q!r}"}
    seen = {key}
    frontier = [(label, key)]
    edges = []
    for _ in range(depth):
        nxt = []
        for lb, k in frontier:
            for rel, other_label, other_key, direction in neighbors_of(lb, k):
                if len(seen) >= MAX_NODES:
                    break
                if direction == "out":
                    edges.append((k, other_key, rel))
                else:
                    edges.append((other_key, k, rel))
                if other_key not in seen:
                    seen.add(other_key)
                    nxt.append((other_label, other_key))
        frontier = nxt
        if not frontier:
            break

    nodes = []
    for k in seen:
        lb, name, props = IDX.get(k, ("?", k, {}))
        nodes.append({"id": k, "label": lb, "label_name": LABEL_NAMED.get(lb, lb),
                      "name": name, "key": k, "root": k == key,
                      "props": {pk: str(pv) for pk, pv in props.items() if pv}})
    # 只留两端都在节点集里的边
    edges = [e for e in edges if e[0] in seen and e[1] in seen]
    return {"root": {"label": label, "label_name": LABEL_NAMED.get(label, label),
                     "name": IDX.get(key, (label, key, {}))[1], "key": key},
            "nodes": nodes, "edges": [{"from": a, "to": b, "rel": r} for a, b, r in edges],
            "truncated": len(seen) >= MAX_NODES}


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, body, ctype="application/json; charset=utf-8"):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        u = urlparse(self.path)
        if u.path == "/":
            self._send(200, (WEB / "index.html").read_bytes(), "text/html; charset=utf-8")
        elif u.path == "/vis-network.min.js":
            self._send(200, VIS.read_bytes(), "application/javascript")
        elif u.path == "/api/neighbors":
            qs = parse_qs(u.query)
            q = (qs.get("q") or [""])[0]
            depth = int((qs.get("depth") or ["2"])[0])
            try:
                body = json.dumps(subgraph(q, depth), ensure_ascii=False).encode("utf-8")
            except Exception as e:
                body = json.dumps({"error": str(e)[:200]}, ensure_ascii=False).encode("utf-8")
            self._send(200, body)
        elif u.path == "/api/stats":
            self._send(200, json.dumps({"nodes": len(IDX), "rels": len(REL)}).encode())
        else:
            self._send(404, b"{}")


def main():
    load_index()
    port = 8770
    srv = ThreadingHTTPServer(("127.0.0.1", port), H)
    print(f"看图页面：http://127.0.0.1:{port}  （Ctrl+C 停）")
    srv.serve_forever()


if __name__ == "__main__":
    sys.exit(main())
