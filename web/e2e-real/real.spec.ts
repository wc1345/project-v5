import { expect, test, type Locator, type Page } from '@playwright/test'

/**
 * 真实模型问答端到端回归（不使用 web/mock）。
 * 依赖：MCP 8771 + experience API 8787 + 本地 LLM 配置（项目根 .env）。
 * 运行：cd web && npx playwright test -c playwright.real.config.ts e2e-real/real.spec.ts
 */

async function loginAs(page: Page, uid: string) {
  await page.goto('/login')
  await page.locator('.login-card input').first().fill(uid)
  await page.locator('.login-card input[type="password"]').fill('Demo12345')
  await page.getByRole('button', { name: /进入工作台/ }).click()
  await page.waitForURL('**/chat')
  await expect(page.getByRole('heading', { name: '今天想从数据里知道什么？' })).toBeVisible()
}

async function askAndWait(page: Page, question: string): Promise<Locator> {
  const input = page.locator('#v5-input')
  await input.fill(question)
  await input.press('Enter')
  // 真实模型通常 5~40 秒；等占位骨架消失、回答卡片出现。
  await expect(page.locator('.answer-pending')).toHaveCount(0, { timeout: 220_000 })
  const answer = page.locator('.answer').last()
  await expect(answer).toBeVisible({ timeout: 30_000 })
  await expect(answer).not.toHaveClass(/answer-error/)
  return answer
}

test.describe('真实模型问答 E2E（真实 agent API + 真实 LLM）', () => {
  test('拟造公司老板指标问答：分产品线营收走真实工具并带来源与图表', async ({ page }) => {
    await loginAs(page, 'demo_boss')
    const answer = await askAndWait(page, '2026 Q3 各产品线营收是多少？')

    await expect(answer).toContainText(/营收|万元|产品线/)
    await expect(page.getByRole('tab', { name: /来源/ })).toBeVisible()
    await expect(page.locator('.workbench-shell .chart-canvas, .workbench-shell table').first()).toBeVisible()
    const paragraphs = await answer.locator('.answer-paragraph').allInnerTexts()
    expect(paragraphs.join('').trim().length).toBeGreaterThan(30)
    await expect(answer.locator('.answer-status')).not.toContainText('权限不足')
  })

  test('模拟销售个人账号：本人合同状态分布按行级范围返回', async ({ page }) => {
    await loginAs(page, 'demo_sales')
    const answer = await askAndWait(page, '我名下合同状态分布')

    await expect(answer).toContainText(/合同/)
    await expect(answer).toContainText(/8/)
    await expect(answer.locator('.answer-status')).not.toContainText('权限不足')
    await expect(page.getByRole('tab', { name: /来源/ })).toBeVisible()
  })

  test('知识图谱：自动深度、切换三跳与径向布局', async ({ page }) => {
    await loginAs(page, 'demo_boss')
    await page.goto('/graph?focus=字节跳动&depth=auto')
    await expect(page.locator('.graph-sidebar h2')).toContainText('字节跳动')
    await expect(page.locator('.graph-toolbar-hint')).toContainText('自动')
    await expect(page.locator('.graph-toolbar-hint')).toContainText('节点')

    await page.getByRole('button', { name: '3 跳' }).click()
    await expect(page).toHaveURL(/depth=3/)
    await expect(page.locator('.graph-toolbar-hint')).toContainText('3 跳')
    await expect(page.locator('.graph-toolbar-hint')).toContainText('布局：径向')
  })

  test('真实企业岗位账号：真实制度问答 + 真实组织人数（独立库 v5_real）', async ({ page }) => {
    await loginAs(page, 'dev_yu')
    const policyAnswer = await askAndWait(page, '查询出差住宿标准')
    await expect(policyAnswer).toContainText(/600|450|住宿/)
    await expect(policyAnswer.locator('.cite-chip').first()).toBeVisible()
    await expect(policyAnswer.locator('.answer-status')).not.toContainText('权限不足')

    const orgAnswer = await askAndWait(page, '现在有多少在职员工？')
    await expect(orgAnswer).toContainText(/17/)
    await expect(orgAnswer.locator('.answer-status')).not.toContainText('权限不足')
    await expect(page.locator('.workbench-shell .chart-canvas, .workbench-shell table').first()).toBeVisible()
  })

  test('真实审批统计问答：approval_query 返回图表与表格', async ({ page, request }) => {
    const login = await request.post('/api/auth/login', {
      data: { username: 'dev_yu', password: 'Demo12345' },
    })
    const { token } = (await login.json()) as { token: string }
    const created = await request.post('/api/approvals', {
      headers: { Authorization: `Bearer ${token}` },
      data: {
        kind: 'travel_application',
        title: 'E2E 统计 · 北京',
        fields: { destination: '北京', days: 2, reason: 'E2E 统计' },
        amount: 1000,
      },
    })
    const { id } = (await created.json()) as { id: string }
    await request.post(`/api/approvals/${id}/submit`, {
      headers: { Authorization: `Bearer ${token}` },
      data: {},
    })

    await loginAs(page, 'ceo_jiang')
    const answer = await askAndWait(page, '按类型统计一下真实审批申请')
    await expect(answer).toContainText(/审批|申请/)
    await expect(answer.locator('.answer-status')).not.toContainText('权限不足')
    await expect(page.locator('.workbench-shell .chart-canvas').first()).toBeVisible()
    await expect(page.locator('.workbench-shell table').first()).toBeVisible()
  })

  test('真实制度分类统计：policy_query 返回图表与表格', async ({ page }) => {
    await loginAs(page, 'dev_yu')
    const answer = await askAndWait(page, '按分类统计一下真实企业制度文档')
    await expect(answer).toContainText(/制度|文档|分类/)
    await expect(answer.locator('.answer-status')).not.toContainText('权限不足')
    await expect(page.locator('.workbench-shell .chart-canvas').first()).toBeVisible()
    await expect(page.locator('.workbench-shell table').first()).toBeVisible()
  })
})
