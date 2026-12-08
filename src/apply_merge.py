"""把同义归并真正应用到边表上。

输入：
  data/processed/triples_norm2.jsonl   规则归并之后的边（951 条）
  data/merge_out/gd_*.jsonl            判官在批内找到的同义组
  data/merge_out/cross_groups.jsonl    跨批补充（判官一次只看 40 个名字，跨批它看不到）
输出：
  data/processed/triples_final.jsonl   可以入图的边
  data/processed/merge_alias.tsv       合并表，可复核

合并链会解析到底：A→B、B→C 的时候，A 最终落到 C。
自连（head == tail）和重复边丢掉。
"""
import json, sys
from pathlib import Path

sys.stdout.reconfigure(encoding='utf-8')
ROOT = Path(r'E:\项目\1')
SRC = ROOT / 'data' / 'processed' / 'triples_norm2.jsonl'
OUTD = ROOT / 'data' / 'merge_out'
DST = ROOT / 'data' / 'processed' / 'triples_final.jsonl'
AMAP = ROOT / 'data' / 'processed' / 'merge_alias.tsv'

rows = [json.loads(l) for l in open(SRC, encoding='utf-8') if l.strip()]

alias = {}
groups = []
for f in sorted(OUTD.glob('gd_*.jsonl')) + [OUTD / 'cross_groups.jsonl']:
    if not f.exists():
        continue
    for l in open(f, encoding='utf-8'):
        if not l.strip():
            continue
        r = json.loads(l)
        names, keep = r['names'], r['keep']
        if keep not in names:
            print(f'  ⚠ 组 {r.get("group")} 的 keep 不在 names 里：{keep}')
            names = names + [keep]
        groups.append(r)
        for n in names:
            if n != keep:
                alias[n] = keep

print(f'{len(groups)} 组，别名 {len(alias)} 条')


def resolve(x, depth=0):
    seen = set()
    while x in alias and x not in seen and depth < 10:
        seen.add(x)
        x = alias[x]
        depth += 1
    return x


out, dropped_self, dropped_dup, touched = [], 0, 0, 0
seen = set()
for r in rows:
    h, t = resolve(r['head']), resolve(r['tail'])
    if h != r['head'] or t != r['tail']:
        touched += 1
    if h == t:
        dropped_self += 1
        continue
    k = (h.lower(), r['rel'], t.lower())
    if k in seen:
        dropped_dup += 1
        continue
    seen.add(k)
    r2 = dict(r)
    r2['head'], r2['tail'] = h, t
    out.append(r2)

with open(DST, 'w', encoding='utf-8') as fh:
    for r in out:
        fh.write(json.dumps(r, ensure_ascii=False) + '\n')

with open(AMAP, 'w', encoding='utf-8') as fh:
    fh.write('from\tto\n')
    for k, v in sorted(alias.items()):
        fh.write(f'{k}\t{resolve(v)}\n')

nodes = {r['head'] for r in out} | {r['tail'] for r in out}
print(f'\n边 {len(rows)} → {len(out)}（自连 {dropped_self}，重复 {dropped_dup}）')
print(f'被改写过的边 {touched} 条')
print(f'节点 {len(nodes)}')
print(f'输出 → {DST}')
print(f'合并表 → {AMAP}')

# 看看合并后哪些名字变粗了
import collections
deg = collections.Counter()
for r in out:
    deg[r['head']] += 1
    deg[r['tail']] += 1
print('\n合并后度数最高的 10 个节点：')
for n, d in deg.most_common(10):
    print(f'  {d:>3}  {n}')
