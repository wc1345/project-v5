# -*- coding: utf-8 -*-
"""建一个真实域账号（同一套流程同时自动建它的 agent：persona 按身份模板生成）。

示例（在 E:\\项目\\v5 下）：
  .venv\\Scripts\\python.exe scripts\\create_account.py \
      --uid zhang_san --name 张三 --dept 技术部 --position 工程师 --level 员工
  # 也给真实组织表补一条员工行（单机/新员工），并指定上级/治理角色：
  .venv\\Scripts\\python.exe scripts\\create_account.py --uid li_si --name 李四 --dept 运营部 \
      --position 部长 --level 经理及以上 --employee-id RE-18 --manager-id RE-01 --with-employee
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--uid", required=True)
    ap.add_argument("--name", default="")
    ap.add_argument("--dept", default="")
    ap.add_argument("--position", default="")
    ap.add_argument("--level", default="")
    ap.add_argument("--roles", default="", help="治理角色，逗号分隔：执行董事,监事,法人")
    ap.add_argument("--employee-id", default="")
    ap.add_argument("--manager-id", default="")
    ap.add_argument("--password", default="Demo12345")
    ap.add_argument("--with-employee", action="store_true", help="同时在 real_employee 建/更新员工行")
    a = ap.parse_args()
    ident = {"uid": a.uid, "name": a.name or a.uid, "department": a.dept, "position": a.position,
             "level": a.level, "roles": [x.strip() for x in a.roles.split(",") if x.strip()],
             "employee_id": a.employee_id, "manager_id": a.manager_id}
    from experience import provision
    res = provision.provision_account(ident, password=a.password, with_employee=a.with_employee)
    print(res)
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
