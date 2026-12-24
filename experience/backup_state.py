# -*- coding: utf-8 -*-
"""备份 experience 的状态目录 + v5 数据库（手动跑；没挂任务计划——先生定的）。

    E:\\项目\\.venv\\Scripts\\python.exe -m experience.backup_state
    E:\\项目\\.venv\\Scripts\\python.exe -m experience.backup_state --state-only

落点：experience/backup/（gitignored）
  state-YYYYMMDD-HHMMSS.zip   state/ 整个目录（plan_history / requests / usage / plan_runs / sessions / experience.lock）
  v5-YYYYMMDD-HHMMSS.dump     pg_dump -Fc v5（整库）
保留：state 最近 7 份、dump 最近 3 份（老的删掉）。
"""
from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import zipfile
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
STATE = HERE / "state"
BACKUP = HERE / "backup"


def _prune(pattern: str, keep: int) -> None:
    files = sorted(BACKUP.glob(pattern))
    for old in files[:-keep] if len(files) > keep else []:
        try:
            old.unlink()
        except Exception:  # noqa: BLE001
            pass


def backup_state(ts: str) -> Path:
    BACKUP.mkdir(parents=True, exist_ok=True)
    out = BACKUP / f"state-{ts}.zip"
    n = 0
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for p in sorted(STATE.rglob("*")):
            if p.is_file():
                z.write(p, p.relative_to(HERE).as_posix())
                n += 1
    _prune("state-*.zip", 7)
    print(f"state → {out}（{n} 个文件，{out.stat().st_size / 1024:.0f} KB）")
    return out


def backup_pg(ts: str) -> Path:
    BACKUP.mkdir(parents=True, exist_ok=True)
    out = BACKUP / f"v5-{ts}.dump"
    exe = shutil.which("pg_dump") or r"E:\condaenvs\pg\Library\bin\pg_dump.exe"
    env = dict(os.environ)
    pwd = env.get("V5_PG_PASSWORD") or env.get("PGPASSWORD") or ""
    if pwd:
        env["PGPASSWORD"] = pwd
    cmd = [exe, "-Fc", "-h", env.get("V5_PG_HOST", "127.0.0.1"), "-p", env.get("V5_PG_PORT", "5432"),
           "-U", env.get("V5_PG_USER", "postgres"), "-d", env.get("V5_PG_DB", "v5"), "-f", str(out)]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=600, env=env)
    if r.returncode != 0:
        print("pg_dump 失败：" + (r.stderr or r.stdout or "")[-300:])
        raise SystemExit(1)
    _prune("v5-*.dump", 3)
    print(f"v5 → {out}（{out.stat().st_size / 1024 / 1024:.1f} MB）")
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--state-only", action="store_true", help="只备份 state/，不跑 pg_dump")
    a = ap.parse_args()
    ts = datetime.now().strftime("%Y%m%d-%H%M%S")
    backup_state(ts)
    if not a.state_only:
        backup_pg(ts)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
