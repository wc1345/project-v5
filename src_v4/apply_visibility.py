"""把 visibility_v4.json 写进 v4_chunks.visibility。

这份表是 WorkBuddy 按 `data/任务说明-V4可见性.md` 标的，12-10 到手。落库之前
先核三件事，全过了才动手写：

  ① ID 一个不多一个不少，且库里真有这些 doc_id
  ② 标签都在词表内（写错的标签不会报错，只会让那份文档谁看不见——最坏的一种错）
  ③ 不是整份全 all（全 all 等于没标）

用法：
  python src_v4/apply_visibility.py            # 只检查，不写
  python src_v4/apply_visibility.py --write    # 检查通过后写库
"""
import json
import os
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
ROOT = Path(__file__).resolve().parent.parent
VIS = ROOT / "data" / "v4" / "visibility_v4.json"
DB = os.environ.get("UL_DB", "selfnotes")
TABLE = "v4_chunks"

# 词表以任务说明为准，多一个少一个都算错
ALLOWED = {"all", "exec", "dept:研发", "dept:SRE", "dept:销售", "dept:客户成功", "dept:财务"}


def main() -> int:
    import psycopg2

    vis = json.loads(VIS.read_text(encoding="utf-8"))
    conn = psycopg2.connect(dbname=DB, user="postgres")
    try:
        cur = conn.cursor()
        cur.execute(f"SELECT doc_id, count(*) FROM {TABLE} GROUP BY doc_id ORDER BY 2 DESC")
        in_db = dict(cur.fetchall())

        bad = 0
        print(f"库里有 {len(in_db)} 个 doc_id／{sum(in_db.values())} 块")
        miss = [d for d in in_db if d not in vis]
        extra = [d for d in vis if d not in in_db]
        if miss:
            print(f"  ✗ 库里有但没标：{miss}"); bad += 1
        if extra:
            print(f"  ✗ 标了但库里没有：{extra}"); bad += 1

        n_all = 0
        print("\n逐份检查：")
        for doc, tags in vis.items():
            wrong = [t for t in tags if t not in ALLOWED]
            if wrong:
                print(f"  ✗ {doc}：标签不在词表 {wrong}"); bad += 1
            if tags == ["all"]:
                n_all += 1
            hit = in_db.get(doc, 0)
            print(f"  {'✗' if wrong else '·'} {doc:34s} {hit:3d} 块  {tags}")
        if n_all >= len(vis):
            print("  ✗ 全给了 all，等于没标"); bad += 1

        if bad:
            print(f"\n{bad} 处不对，没写库。")
            return 1
        print(f"\n检查通过：{len(vis)} 份｜all 全开 {n_all} 份｜受限 {len(vis)-n_all} 份")
        if "--write" not in sys.argv:
            print("（只检查，没写。要写加 --write）")
            return 0

        for doc, tags in vis.items():
            cur.execute(f"UPDATE {TABLE} SET visibility = %s WHERE doc_id = %s", (tags, doc))
        conn.commit()
        cur.execute(f"SELECT doc_id, visibility, count(*) FROM {TABLE} GROUP BY 1,2 ORDER BY 1")
        print("\n写完了，现在库里是这样：")
        for d, v, c in cur.fetchall():
            print(f"  {d:34s} {c:3d} 块  {v}")
        return 0
    finally:
        conn.close()


if __name__ == "__main__":
    raise SystemExit(main())
