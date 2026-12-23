# -*- coding: utf-8 -*-
"""apply_backfill.py — P2.5 收尾：把 tables_aligned 应用回 raw/structured。

安全约束：
  · 应用前先跑 build_from_tables.py，校验不通过直接退出；
  · 首次应用把原 raw/structured 全量备份到 raw/structured_pre_p25/；
  · 备份已存在时默认拒绝，确需重跑加 --force；
  · 不复制 _schema.yaml（它是回填侧元数据，不属于业务表）。

用法：
    ..\\ai企业\\.venv\\Scripts\\python.exe data_gen\\apply_backfill.py
    ..\\ai企业\\.venv\\Scripts\\python.exe data_gen\\apply_backfill.py --dry-run
    ..\\ai企业\\.venv\\Scripts\\python.exe data_gen\\apply_backfill.py --force
"""
from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RAW = ROOT / "data" / "raw"
STRUCT = RAW / "structured"
ALIGNED = RAW / "tables_aligned"
BACKUP = RAW / "structured_pre_p25"
REPORT = ROOT / "data" / "build" / "p25_apply_report.json"


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--force", action="store_true", help="备份已存在时仍覆盖")
    ap.add_argument("--dry-run", action="store_true", help="只检查，不写文件")
    args = ap.parse_args(argv)

    if not ALIGNED.exists():
        print("缺少 tables_aligned，请先跑 data_gen/backfill_tables.py")
        return 1
    files = sorted(p for p in ALIGNED.glob("*.csv") if p.name != "_schema.yaml")
    if len(files) != 68:
        print(f"tables_aligned 应有 68 个 CSV（67 表 + _edges），实际 {len(files)}")
        return 1
    missing = [p.name for p in files if not (STRUCT / p.name).exists()]
    if missing:
        print(f"structured 缺少对应文件：{missing[:5]}")
        return 1

    print("应用前校验 tables_aligned ...")
    p = subprocess.run([sys.executable, str(ROOT / "data_gen" / "build_from_tables.py")],
                       cwd=str(ROOT), capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    if p.returncode != 0 or "P2.5 校验：PASS" not in (p.stdout or ""):
        print((p.stdout or "")[-800:])
        print("校验未通过，拒绝 apply")
        return 1
    print("校验 PASS")

    if BACKUP.exists() and any(BACKUP.iterdir()) and not args.force:
        print(f"备份已存在：{BACKUP}；确需重跑请加 --force")
        return 1
    if args.dry_run:
        print(f"dry-run：将备份 {len(list(STRUCT.glob('*')))} 个文件，覆盖 {len(files)} 个 CSV")
        return 0

    BACKUP.mkdir(parents=True, exist_ok=True)
    backed = 0
    for src in sorted(STRUCT.glob("*")):
        if src.is_file():
            shutil.copy2(src, BACKUP / src.name)
            backed += 1
    print(f"已备份 {backed} 个文件 -> {BACKUP}")

    applied = []
    for src in files:
        dst = STRUCT / src.name
        shutil.copy2(src, dst)
        if sha(dst) != sha(src):
            print(f"复制后哈希不一致：{src.name}")
            return 1
        applied.append(src.name)
    print(f"已应用 {len(applied)} 个 CSV -> {STRUCT}")

    report = {
        "applied_at": datetime.now().isoformat(timespec="seconds"),
        "source": str(ALIGNED.relative_to(ROOT)),
        "target": str(STRUCT.relative_to(ROOT)),
        "backup": str(BACKUP.relative_to(ROOT)),
        "backup_files": backed,
        "applied_files": len(applied),
        "files": applied,
    }
    REPORT.parent.mkdir(parents=True, exist_ok=True)
    REPORT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"report -> {REPORT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
