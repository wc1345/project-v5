"""试算：如果按「出现次数 ≥ N」自动把没归并的名字升成新类，会建出什么东西来。

结论要靠数字说话——126 个名字里有多少够格、够格的又是不是真关系。
只读 triples_all.jsonl 和 merge_proposal_v4.json，不写任何文件。
"""
import json
import sys
from collections import Counter, defaultdict

sys.stdout.reconfigure(encoding="utf-8")
V4 = r"E:\项目\1\data\v4"

prop = json.load(open(f"{V4}\\merge_proposal_v4.json", encoding="utf-8"))
未归 = [u["name"] for u in prop["unmerged"]]
已有 = set()
for g in (prop.get("rel") or []):
    if isinstance(g, dict):
        已有.add(g.get("target") or g.get("name"))
        for m in (g.get("members") or []):
            已有.add(m if isinstance(m, str) else m.get("name"))

计数 = Counter()
两端 = defaultdict(Counter)
样例 = defaultdict(list)
总 = 0
with open(f"{V4}\\triples_all.jsonl", encoding="utf-8") as f:
    for ln in f:
        if not ln.strip():
            continue
        t = json.loads(ln)
        总 += 1
        r = t.get("rel") or ""
        计数[r] += 1
        if len(样例[r]) < 1:
            样例[r].append(f"{t.get('head')} —{r}→ {t.get('tail')}")
        两端[r][f"{t.get('head_type')}→{t.get('tail_type')}"] += 1

print(f"三元组 {总} 条，关系名 {len(计数)} 个，其中已归并 {len(已有 & set(计数))} 个")
print(f"未归并名单 {len(未归)} 个\n")

桶 = Counter()
for n in 未归:
    c = 计数.get(n, 0)
    桶["≥20" if c >= 20 else "10–19" if c >= 10 else "5–9" if c >= 5 else "2–4" if c >= 2 else "0–1"] += 1
print("未归并名字按出现次数分布：", dict(桶), "\n")

print("出现 ≥5 次的未归并名字（这些是「自动升类」会碰到的）：")
for n in sorted(未归, key=lambda x: -计数.get(x, 0)):
    c = 计数.get(n, 0)
    if c < 5:
        continue
    pairs = 两端[n].most_common(2)
    主 = pairs[0][1] / c if c else 0
    print(f"  {n:8s} {c:3d} 次　主类型对 {pairs[0][0] if pairs else '-'} 占 {主:.0%}"
          f"　例：{样例[n][0] if 样例[n] else ''}")

print("\n按「次数≥10 且主类型对占比≥80%」这条规则，会自动升成新类的：")
升 = [n for n in 未归 if 计数.get(n, 0) >= 10
      and 两端[n] and 两端[n].most_common(1)[0][1] / 计数[n] >= 0.8]
for n in 升:
    print(f"  {n}（{计数[n]} 次，{两端[n].most_common(1)[0][0]}）")
print(f"\n合计 {len(升)} 个会升类；其余 {len(未归)-len(升)} 个留在候选池")
