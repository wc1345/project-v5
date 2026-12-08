"""把重判的 20 条覆盖回原来的判定，生成一份合并后的判定目录（不动 data/verdicts）。

原目录留着：它是对「当时那批批文件」的记录，改了就对不上账了。
新目录 data/verdicts_merged/ 是「这批重判之后应该是的样子」。

用法：
  E:/项目/.venv/Scripts/python.exe src/merge_verdicts.py
然后：
  E:/项目/.venv/Scripts/python.exe src/apply_verdicts.py --verdicts data/verdicts_merged
"""
import json, shutil, sys
from pathlib import Path

sys.stdout.reconfigure(encoding='utf-8')
ROOT = Path(r'E:\项目\1')
VD = ROOT / 'data' / 'verdicts'
FIX = ROOT / 'data' / 'verdicts_fix'
OUT = ROOT / 'data' / 'verdicts_merged'
MAP = ROOT / 'data' / 'verify_fix' / 'map.json'
PER = 40


def main():
    if OUT.exists():
        shutil.rmtree(OUT)
    OUT.mkdir(parents=True)

    by_batch = {}          # 批号 -> 行列表（保持顺序）
    for f in sorted(VD.glob('vd_*.jsonl')):
        n = int(f.stem.split('_')[1])
        rows = [json.loads(l) for l in f.read_text(encoding='utf-8').splitlines() if l.strip()]
        by_batch[n] = rows
        (OUT / f.name).write_text(
            '\n'.join(json.dumps(r, ensure_ascii=False) for r in rows) + '\n', encoding='utf-8')

    mp = json.load(open(MAP, encoding='utf-8'))
    fix = {}
    for f in sorted(FIX.glob('vd_*.jsonl')):
        for l in f.read_text(encoding='utf-8').splitlines():
            if l.strip():
                v = json.loads(l)
                fix[v['index']] = v

    if len(fix) != len(mp):
        sys.exit(f'重判结果 {len(fix)} 条，映射表 {len(mp)} 条，对不上，先别往下走')

    changed = []
    for m in mp:
        pos = m['edge_pos']
        bn, idx = pos // PER + 1, pos % PER + 1
        new = fix[m['index']]
        old = by_batch.get(bn, [])
        if idx - 1 >= len(old):
            sys.exit(f'映射越界：批 {bn} 第 {idx} 条，这一批只有 {len(old)} 条')
        o, n_ = old[idx - 1], new
        same = all(o.get(k) == n_.get(k) for k in ('supported', 'direction_ok', 'rel_ok'))
        changed.append((bn, idx, o, n_, same))
        old[idx - 1] = {**n_, 'index': idx}

    for n, rows in by_batch.items():
        (OUT / f'vd_{n:02d}.jsonl').write_text(
            '\n'.join(json.dumps(r, ensure_ascii=False) for r in rows) + '\n', encoding='utf-8')

    flip = [c for c in changed if not c[4]]
    print(f'覆盖 {len(changed)} 条，判定真的变了的 {len(flip)} 条：')
    for bn, idx, o, n_, _ in flip:
        e = [m for m in mp if m['edge_pos'] == (bn - 1) * PER + idx - 1][0]['edge']
        print(f"  批{bn:02d} 条{idx:>2}  {e['head']} -{e['rel']}-> {e['tail']}")
        print(f"      旧 {o.get('supported')}/{o.get('direction_ok')}/{o.get('rel_ok')}"
              f"  →  新 {n_.get('supported')}/{n_.get('direction_ok')}/{n_.get('rel_ok')}")
    print(f'\n合并后的判定在 {OUT}（原目录 {VD} 一个字节没动）')


if __name__ == '__main__':
    main()
