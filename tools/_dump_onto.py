"""把本体文件的骨架打出来，讨论用。只读。"""
import json
import sys

sys.stdout.reconfigure(encoding="utf-8")
o = json.load(open(r"E:\项目\1\data\v4\ontology_v4.json", encoding="utf-8"))
print("version:", o["version"], "| created:", o["created"], "| source:", o["source"])
print("stats:", json.dumps(o["stats"], ensure_ascii=False))
print("\n--- changelog ---")
for c in o["changelog"]:
    print(" ", c)
print("\n--- 关系类 %d 个（括号里是出现次数）---" % len(o["relations"]))
print("、".join(f"{r['name']}({r['count']})" for r in o["relations"]))
print("\n--- 实体类 %d 个 ---" % len(o["classes"]))
print("、".join(f"{c['name']}({c['count'] if 'count' in c else ''})" for c in o["classes"]))
print("\n--- 未归并的名字 %d 个，前 20 ---" % len(o["unmerged_names"]))
print("、".join(o["unmerged_names"][:20]))
print("\n--- 丢弃 ---")
print("名字:", o["dropped_names"], "关系:", o["dropped_rel_classes"])
