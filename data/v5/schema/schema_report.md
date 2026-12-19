# V5 字段级 schema 草案（自动生成）

表 68 张。主键是从数据里推的：先试单列唯一，不行再试两列、三列。

| 表 | 行 | 主键 | 列数 | 外键候选 |
|---|---|---|---|---|
| customer | 60 | customer_id | 11 | 0 |
| lead | 12 | lead_id | 12 | 0 |
| customer_service_rel | 188 | customer_name, service_name | 6 | 0 |
| customer_followup | 182 | followup_id | 7 | 1 |
| contract | 147 | contract_id | 12 | 1 |
| order | 438 | order_id | 8 | 2 |
| invoice | 1606 | invoice_id | 9 | 2 |
| receipt | 1390 | receipt_id | 9 | 2 |
| refund | 4 | refund_id | 6 | 0 |
| competition_intel | 100 | intel_id | 8 | 0 |
| asset | 60 | asset_id | 13 | 2 |
| employee | 150 | employee_id | 15 | 2 |
| department | 12 | department_id | 7 | 0 |
| team | 23 | team_id | 5 | 0 |
| product_line | 8 | product_line_id | 3 | 0 |
| product | 25 | product_id | 5 | 0 |
| model_catalog | 10 | model_name, version, effective_from | 8 | 0 |
| api_tenant | 45 | tenant_id | 8 | 0 |
| api_key | 58 | key_id | 6 | 1 |
| quota_plan | 47 | plan_id | 8 | 1 |
| api_usage_daily | 20584 | date, tenant_id, model_name | 12 | 1 |
| api_billing_month | 675 | tenant_id, month, model_name | 9 | 1 |
| api_incident | 55 | incident_id | 11 | 1 |
| model_perf_month | 74 | month, model_name | 7 | 0 |
| customer_health | 620 | tenant_id, month | 7 | 1 |
| gpu_cluster | 5 | cluster_id | 9 | 0 |
| gpu_order | 63 | order_id | 13 | 2 |
| gpu_usage_daily | 16352 | date, order_id | 11 | 3 |
| gpu_revenue_month | 63 | month, cluster_id | 8 | 1 |
| gpu_cost_month | 63 | month, cluster_id | 11 | 1 |
| hardware_failure | 62 | failure_id | 12 | 1 |
| training_job | 60 | job_id | 13 | 2 |
| agent_template | 18 | template_id | 8 | 0 |
| subscription | 55 | subscription_id | 11 | 1 |
| agent_app | 85 | app_id | 13 | 4 |
| seat_usage_month | 368 | subscription_id, month | 8 | 2 |
| app_usage_daily | 11948 | date, app_id | 9 | 2 |
| agentops_monitor | 57 | monitor_id | 10 | 1 |
| agent_billing_month | 336 | display | 9 | 1 |
| project | 41 | project_id | 12 | 1 |
| milestone | 164 | milestone_id | 7 | 1 |
| sprint | 343 | sprint_id | 6 | 1 |
| task | 9020 | task_id | 10 | 2 |
| bug | 2378 | bug_id | 9 | 1 |
| test_case | 3485 | case_id | 6 | 1 |
| test_run | 8752 | run_id | 7 | 2 |
| deploy_record | 205 | deploy_id | 7 | 1 |
| acceptance | 30 | acceptance_id | 6 | 0 |
| sla_record | 90 | sla_id | 7 | 1 |
| change_order | 18 | change_id | 6 | 0 |
| model_version | 18 | display | 9 | 0 |
| experiment | 60 | exp_id | 12 | 0 |
| dataset | 25 | dataset_id | 9 | 0 |
| revenue_monthly | 138 | display | 7 | 0 |
| revenue_detail | 1957 | customer_name, month, business_line | 4 | 1 |
| cost_record | 230 | month, display | 5 | 0 |
| project_cost | 327 | display | 6 | 1 |
| budget | 96 | quarter, department | 6 | 0 |
| salary_record | 2745 | employee_id, month | 9 | 1 |
| attendance_monthly | 2745 | employee_id, month | 8 | 1 |
| customer_satisfaction | 80 | survey_id | 7 | 1 |
| sales_commission | 438 | commission_id | 10 | 1 |
| purchase_request | 120 | request_id | 11 | 0 |
| training_record | 300 | record_id | 10 | 2 |
| expense_claim | 420 | claim_id | 12 | 0 |
| cash_flow | 251 | txn_id | 11 | 1 |
| business_line_mapping | 8 | product_line | 4 | 0 |
| job_level_system | 9 | level | 5 | 0 |


## 外键候选（按表）
### customer_followup
- `target_name` → `customer_service_rel.customer_name`（覆盖 100%，25 个值）
### contract
- `customer_name` → `customer.name`（覆盖 100%，59 个值）
### order
- `contract_id` → `contract.contract_id`（覆盖 100%，147 个值）
- `customer_name` → `customer.name`（覆盖 100%，59 个值）
### invoice
- `order_id` → `order.order_id`（覆盖 100%，431 个值）
- `customer_name` → `customer.name`（覆盖 100%，59 个值）
### receipt
- `invoice_id` → `invoice.invoice_id`（覆盖 100%，1328 个值）
- `customer_name` → `customer.name`（覆盖 100%，59 个值）
### asset
- `owner_name` → `employee.name`（覆盖 100%，49 个值）
- `cluster_id` → `gpu_cluster.cluster_id`（覆盖 100%，5 个值）
### employee
- `team_id` → `team.team_id`（覆盖 100%，23 个值）
- `manager_id` → `employee.employee_id`（覆盖 100%，33 个值）
### api_key
- `tenant_id` → `api_tenant.tenant_id`（覆盖 100%，45 个值）
### quota_plan
- `tenant_id` → `api_tenant.tenant_id`（覆盖 100%，45 个值）
### api_usage_daily
- `tenant_id` → `api_tenant.tenant_id`（覆盖 100%，45 个值）
### api_billing_month
- `tenant_id` → `api_tenant.tenant_id`（覆盖 100%，45 个值）
### api_incident
- `tenant_id` → `api_tenant.tenant_id`（覆盖 100%，30 个值）
### customer_health
- `tenant_id` → `api_tenant.tenant_id`（覆盖 100%，34 个值）
### gpu_order
- `cluster_id` → `gpu_cluster.cluster_id`（覆盖 100%，5 个值）
- `customer_name` → `customer.name`（覆盖 100%，46 个值）
### gpu_usage_daily
- `order_id` → `gpu_order.order_id`（覆盖 100%，62 个值）
- `cluster_id` → `gpu_cluster.cluster_id`（覆盖 100%，5 个值）
- `customer_name` → `customer.name`（覆盖 100%，45 个值）
### gpu_revenue_month
- `cluster_id` → `gpu_cluster.cluster_id`（覆盖 100%，5 个值）
### gpu_cost_month
- `cluster_id` → `gpu_cluster.cluster_id`（覆盖 100%，5 个值）
### hardware_failure
- `cluster_id` → `gpu_cluster.cluster_id`（覆盖 100%，5 个值）
### training_job
- `customer_name` → `customer.name`（覆盖 100%，10 个值）
- `cluster_id` → `gpu_cluster.cluster_id`（覆盖 100%，4 个值）
### subscription
- `customer_name` → `customer.name`（覆盖 100%，52 个值）
### agent_app
- `customer_name` → `customer.name`（覆盖 100%，52 个值）
- `template_id` → `agent_template.template_id`（覆盖 100%，18 个值）
- `template_name` → `agent_template.name`（覆盖 100%，18 个值）
- `subscription_id` → `subscription.subscription_id`（覆盖 100%，52 个值）
### seat_usage_month
- `subscription_id` → `subscription.subscription_id`（覆盖 100%，55 个值）
- `customer_name` → `customer.name`（覆盖 100%，52 个值）
### app_usage_daily
- `app_id` → `agent_app.app_id`（覆盖 100%，59 个值）
- `customer_name` → `customer.name`（覆盖 100%，47 个值）
### agentops_monitor
- `customer_name` → `customer.name`（覆盖 100%，5 个值）
### agent_billing_month
- `customer_name` → `customer.name`（覆盖 100%，48 个值）
### project
- `customer_name` → `customer.name`（覆盖 100%，38 个值）
### milestone
- `project_id` → `project.project_id`（覆盖 100%，41 个值）
### sprint
- `project_id` → `project.project_id`（覆盖 100%，41 个值）
### task
- `project_id` → `project.project_id`（覆盖 100%，41 个值）
- `sprint_id` → `sprint.sprint_id`（覆盖 100%，343 个值）
### bug
- `project_id` → `project.project_id`（覆盖 100%，41 个值）
### test_case
- `project_id` → `project.project_id`（覆盖 100%，41 个值）
### test_run
- `case_id` → `test_case.case_id`（覆盖 100%，3485 个值）
- `project_id` → `project.project_id`（覆盖 100%，41 个值）
### deploy_record
- `project_id` → `project.project_id`（覆盖 100%，41 个值）
### sla_record
- `project_id` → `project.project_id`（覆盖 100%，13 个值）
### revenue_detail
- `customer_name` → `customer.name`（覆盖 100%，59 个值）
### project_cost
- `project_id` → `project.project_id`（覆盖 100%，39 个值）
### salary_record
- `employee_id` → `employee.employee_id`（覆盖 100%，146 个值）
### attendance_monthly
- `employee_id` → `employee.employee_id`（覆盖 100%，146 个值）
### customer_satisfaction
- `customer_name` → `customer.name`（覆盖 100%，10 个值）
### sales_commission
- `customer_name` → `customer.name`（覆盖 100%，59 个值）
### training_record
- `employee_id` → `employee.employee_id`（覆盖 100%，128 个值）
- `employee_name` → `employee.name`（覆盖 100%，128 个值）
### cash_flow
- `ref_id` → `purchase_request.request_id`（覆盖 100%，29 个值）