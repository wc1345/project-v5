# -*- coding: utf-8 -*-
"""names_cn.py — 文件名中文化（英文表名 → 中文文件名）

代码内部仍用英文表名（SQL/主键/外键稳定），落盘文件名统一中文，便于业务方直接查阅。
"""
from __future__ import annotations

TABLE_CN = {
    # S0 主数据
    "customer": "客户", "customer_service_rel": "客户服务关系", "lead": "线索客户",
    "customer_followup": "客户跟进", "contract": "合同", "order": "订单",
    "invoice": "发票", "receipt": "回款", "refund": "退款", "competition_intel": "竞品情报",
    "employee": "员工", "department": "部门", "team": "小组", "product_line": "产品线", "product": "产品",
    "asset": "资产", "sales_commission": "销售佣金", "purchase_request": "采购申请",
    "training_record": "培训记录", "project_cost": "项目成本分摊", "expense_claim": "报销单",
    "cash_flow": "资金流水",
    # L1 大模型 API
    "api_tenant": "API租户", "api_key": "API密钥", "quota_plan": "配额套餐", "model_catalog": "模型目录",
    "api_usage_daily": "API日用量", "api_billing_month": "API月账单", "api_incident": "API事件",
    "model_perf_month": "模型月性能", "customer_health": "客户健康度",
    # L2 GPU
    "gpu_cluster": "GPU集群", "gpu_order": "GPU订单", "gpu_usage_daily": "GPU日用量",
    "gpu_revenue_month": "GPU月收入", "gpu_cost_month": "GPU月成本",
    "hardware_failure": "硬件故障", "training_job": "训练任务",
    # L3 Agent
    "agent_template": "Agent模板", "subscription": "订阅", "agent_app": "Agent应用",
    "seat_usage_month": "席位月用量", "app_usage_daily": "应用日用量",
    "agentops_monitor": "AgentOps监控", "agent_billing_month": "Agent月账单",
    # L4 解决方案
    "project": "项目", "milestone": "里程碑", "sprint": "迭代", "task": "任务", "bug": "缺陷",
    "test_case": "测试用例", "test_run": "测试执行", "deploy_record": "发布记录",
    "acceptance": "验收单", "sla_record": "SLA月报", "change_order": "变更单",
    # R0 研发
    "model_version": "模型版本", "experiment": "实验", "dataset": "数据集",
    # C0 公司
    "revenue_monthly": "月营收", "revenue_detail": "营收明细", "cost_record": "成本记录",
    "budget": "预算", "salary_record": "薪酬记录", "attendance_monthly": "考勤月报",
    "customer_satisfaction": "客户满意度",
    # N0
    "faqs": "常见问题",
}


def cn(name: str) -> str:
    return TABLE_CN.get(name, name)
