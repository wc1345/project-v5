#!/usr/bin/env bash
# 第二轮验收（7 段）。原始输出进 round2_run.log
cd "E:/项目/1" || exit 1
PY="E:/项目/.venv/Scripts/python.exe"
LOG="data/v3/round2_run.log"
: > "$LOG"
say(){ echo "$@" | tee -a "$LOG"; }
run(){ say ""; say "──────── $1 ────────"; "$PY" src_v3/agent_v3.py --role "$2" --session "$3" "$4" 2>&1 | tee -a "$LOG"; }

"$PY" -c "import psycopg2;c=psycopg2.connect(dbname='selfnotes',user='postgres');cur=c.cursor();cur.execute('TRUNCATE v3_requests RESTART IDENTITY');c.commit();print('v3_requests 已清空')" | tee -a "$LOG"

run "1 陈屿：首 token SLA"          陈屿 r1 "首 token 的 SLA 是多少"
run "2 许白：首 token SLA"          许白 r2 "首 token 的 SLA 是多少"
run "3 梁听：首 token SLA"          梁听 r3 "首 token 的 SLA 是多少"
run "4 许白：请假"                  许白 r4 "我 12 月 20 到 22 号想请假"
run "5 郑野：我有什么要处理的"       郑野 r5 "我有什么要处理的"
run "6 郑野：批准 #1"               郑野 r5 "批准 #1"

say ""
say "──────── 7 落表实况 ────────"
"$PY" -c "
import psycopg2
c=psycopg2.connect(dbname='selfnotes',user='postgres');cur=c.cursor()
cur.execute('select id,requester,role,kind,status,approver,decided_at from v3_requests order by id')
for r in cur.fetchall(): print(r)
" 2>&1 | tee -a "$LOG"
