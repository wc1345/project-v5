"""归并第二步：把实体名分批给判官，让它自己找出「其实是同一个东西」的组。

为什么不像上一轮那样给「对」：规则配出来的对噪声太大——
`missing task weights` vs `missing dataset path` 只是都带 missing，
`CLI` vs `CLIP` 只是字形像。给对只会把噪声当题目。
改成给一批名字（40 个），让它在一批里找同义组：视野完整，判定次数也少。

只写清单，不改任何边表。
"""
import json, sys, collections
from pathlib import Path

sys.stdout.reconfigure(encoding='utf-8')
ROOT = Path(r'E:\项目\1')
SRC = ROOT / 'data' / 'processed' / 'triples_norm2.jsonl'
OUT = ROOT / 'data' / 'merge'
PER = 40

rows = [json.loads(l) for l in open(SRC, encoding='utf-8') if l.strip()]

cnt = collections.Counter()
typ = {}
example = {}
for r in rows:
    for side in ('head', 'tail'):
        n = r[side]
        cnt[n] += 1
        typ.setdefault(n, r[f'{side}_type'])
        if n not in example:
            example[n] = f"{r['head']} -{r['rel']}-> {r['tail']}"

# 谁进名单：坑全进（重复重灾区），其他类型只要出现 >=2 次的（碎片先不管）
pit = [n for n in cnt if typ.get(n) == 'Pitfall']
other = [n for n in cnt if typ.get(n) != 'Pitfall' and cnt[n] >= 2]
# 坑按名字长度排（短的更像正经名，长的像整句），再按度数
pit.sort(key=lambda n: (len(n), -cnt[n]))
other.sort(key=lambda n: (-cnt[n], n))
names = pit + other
print(f'坑 {len(pit)} 个，其他出现>=2 次的 {len(other)} 个，共 {len(names)} 个名字')

OUT.mkdir(parents=True, exist_ok=True)
for f in OUT.glob('grp_*.txt'):
    f.unlink()

mp, batches = [], [names[i:i + PER] for i in range(0, len(names), PER)]
for bi, part in enumerate(batches, 1):
    lines = [f'# 第 {bi} 批，共 {len(batches)} 批（{len(part)} 个名字）', '']
    for j, n in enumerate(part, 1):
        lines.append(f'{j:>2}. {n}   [{typ.get(n,"?")}，出现 {cnt[n]} 次]')
        lines.append(f'    例：{example.get(n,"")}')
    (OUT / f'grp_{bi:02d}.txt').write_text('\n'.join(lines) + '\n', encoding='utf-8')
    mp.append({'batch': bi, 'names': part})

(OUT / 'map.json').write_text(json.dumps(mp, ensure_ascii=False, indent=1), encoding='utf-8')
print(f'切成 {len(batches)} 批 → {OUT}')
print('\n第一批前 8 个看下：')
for n in batches[0][:8]:
    print(f'  {n}  [{typ.get(n)}]')
