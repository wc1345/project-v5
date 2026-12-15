"""试算：拿一个人做「评价」这类题，图里到底有多少料，缺什么。

只读 Neo4j + 三元组，不改任何东西。目的是让「能不能推理」变成数字，不靠感觉。
"""
import json
import sys
from collections import Counter

sys.stdout.reconfigure(encoding="utf-8")
sys.path.insert(0, r"E:\项目\1\src_v4")

import kg_v4  # noqa: E402

人啊 = "许白"


def 查(q, **kw):
    with kg_v4._driver().session() as s:
        return s.run(q, **kw).data()


print(f"① {人啊} 的一跳事实，按关系类分组")
rows = 查("""
MATCH (a) WHERE any(l IN labels(a) WHERE l STARTS WITH 'V4_') AND a.name = $n
MATCH (a)-[r]-(b)
RETURN type(r) AS 关系, coalesce(r.raw_rel, '') AS 原话,
       b.name AS 对方, r.evidence AS 出处
""", n=人啊)
分组 = Counter(r["关系"] for r in rows)
print(f"   共 {len(rows)} 条边，{len(分组)} 种关系：")
for k, v in 分组.most_common():
    print(f"     {k:18s} {v}")
print("   样例：")
for r in rows[:8]:
    print(f"     [{r['关系']}] {人啊} ↔ {r['对方']}　（{r['原话']}）{r['出处']}")

print("\n② 这些边里，哪些能拿来判「业绩」")
可评 = [r for r in rows if r["关系"] in
        ("SUBMITS", "REVIEWED", "REMEDIED_BY", "RESPONSIBLE", "MEASURES", "OCCURRED_AT")]
print(f"   可用的 {len(可评)} 条：{Counter(r['关系'] for r in 可评).most_common()}")

print("\n③ 语料里有没有「考核/绩效/奖金」这类口径材料")
样本 = ["绩效", "考核", "年终", "奖金", "KPI", "目标值", "评级", "晋升"]
目录 = [json.loads(l) for l in open(r"E:\项目\1\data\v4\triples_all.jsonl",
                                  encoding="utf-8") if l.strip()]
for w in 样本:
    命中 = [t for t in 目录 if w in json.dumps(t, ensure_ascii=False)]
    print(f"   {w:4s} 出现在 {len(命中)} 条三元组里"
          + (f"　例：{命中[0].get('head')} —{命中[0].get('rel')}→ {命中[0].get('tail')}"
             if 命中 else "　（没有）"))

print("\n④ 同职级有没有可比的人（否则「好」没有参照）")
for 级 in ("P6", "P7"):
    n = 查("""MATCH (p)-[r]->(v) WHERE any(l IN labels(p) WHERE l STARTS WITH 'V4_')
             AND toString(p.name) CONTAINS '许白' AND toString(v.name) = $g
             RETURN count(*) AS n""", g=级)[0]["n"]
    print(f"   许白 职级 {级} 的边：{n}")
同行 = 查("""MATCH (p)-[r]->(v) WHERE any(l IN labels(p) WHERE l STARTS WITH 'V4_')
            AND toString(v.name) = 'P6'
            RETURN keys(p) AS k LIMIT 1""")
print(f"   节点上有哪些属性：{同行[0]['k'] if 同行 else '（没有 P6）'}")
