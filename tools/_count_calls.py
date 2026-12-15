import re
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
t = Path(r"E:\项目\1\data\v4\_eval_lc.log").read_text(encoding="utf-8", errors="replace")
cs = []
for line in t.splitlines():
    if "用了" not in line:
        continue
    seg = line.split("用了", 1)[1].strip()
    执行 = [x for x in re.split(r"[+＋]", seg) if x.strip() and "未执行" not in x]
    cs.append(0 if seg.startswith("（无") else len(执行))
print(f"题数 {len(cs)}　执行过 {sum(cs)}　平均 {sum(cs)/len(cs):.1f}　最多 {max(cs)}　零调用 {cs.count(0)}")
