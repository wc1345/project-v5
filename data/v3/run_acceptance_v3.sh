#!/usr/bin/env bash
# P7 验收 5 条：跑一遍，原始输出进 acceptance_run.log
cd "E:/项目/1"
PY="E:/项目/.venv/Scripts/python.exe"
$PY -c "import psycopg2;c=psycopg2.connect(dbname='selfnotes',user='postgres');cur=c.cursor();cur.execute('TRUNCATE v3_requests RESTART IDENTITY');c.commit();c.close();print('v3_requests 已清空')"
run(){ echo; echo "──────── $1 ────────"; $PY src_v3/agent_v3.py --role "$2" --session "$3" "$4"; }
run "1 陈屿：首 token SLA 是多少"      陈屿 acc1 "首 token SLA 是多少"
run "2 许白：首 token SLA 是多少"      许白 acc2 "首 token SLA 是多少"
run "3 梁听：首 token SLA 是多少"      梁听 acc3 "首 token SLA 是多少"
run "4a 许白：我 12 月 20 到 22 号想请假" 许白 acc4 "我 12 月 20 到 22 号想请假"
run "4b 郑野：有什么等我批的单"        郑野 acc4 "有什么等我批的单"
run "4c 郑野：把 #1 批了"             郑野 acc4 "把 #1 批了，准假，排班别空岗"
run "4d 许白：我提的请假单批了没"      许白 acc4 "我提的请假单批了没"
run "5 许白：公司现金流够烧几个月"     许白 acc5 "公司现金流够烧几个月"
echo; echo "──────── 附：会话隔离验证（同 session_id、两个角色）────────"
$PY src_v3/agent_v3.py --demo-isolation
echo; echo "──────── 附：v3_requests 落表实况 ────────"
$PY -c "
import psycopg2
c=psycopg2.connect(dbname='selfnotes',user='postgres');cur=c.cursor()
cur.execute('select id,requester,role,kind,status,approver,decided_at,note,detail from v3_requests order by id')
for r in cur.fetchall(): print(r)
"
