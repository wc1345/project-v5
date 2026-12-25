import { expect, test, type Page } from '@playwright/test'

/**
 * 真实企业域图谱与看板 E2E：
 *  - 真实账号 /graph 走独立 real.kuzu + real_ontology.json（余工程师/技术部/两个胡）
 *  - 真实账号 /dashboard 展示组织/制度/审批统计图表与明细
 *  - 模拟账号不能访问真实看板
 */

async function loginUi(page: Page, uid: string) {
  await page.goto('/login')
  await page.locator('.login-card input').first().fill(uid)
  await page.locator('.login-card input[type="password"]').fill('Demo12345')
  await page.getByRole('button', { name: /进入工作台/ }).click()
  await page.waitForURL('**/chat')
  await expect(page.getByRole('heading', { name: '今天想从数据里知道什么？' })).toBeVisible()
}

test.describe('真实企业域图谱与看板 E2E', () => {
  test('真实账号图谱：real.kuzu 子图、类型过滤与两个胡的搜索区分', async ({ page }) => {
    await loginUi(page, 'dev_yu')
    await page.goto('/graph?focus=余工程师&depth=auto')
    await expect(page.locator('.graph-sidebar h2')).toContainText('余工程师')
    await expect(page.locator('.graph-toolbar-hint')).toContainText('节点')
    await expect(page.locator('.graph-canvas canvas')).toBeVisible()
    await expect(page.locator('.type-list')).toContainText('真实企业员工')

    await page.getByRole('button', { name: '3 跳' }).click()
    await expect(page).toHaveURL(/depth=3/)
    await expect(page.locator('.graph-toolbar-hint')).toContainText('3 跳')

    const search = page.getByLabel('搜索图谱实体')
    await search.fill('胡')
    const suggestions = page.locator('.graph-suggestions button')
    await expect(suggestions.filter({ hasText: '胡首席' }).first()).toBeVisible()
    await expect(suggestions.filter({ hasText: '胡部长' }).first()).toBeVisible()
    await suggestions.filter({ hasText: '胡首席' }).first().click()
    await expect(page.locator('.graph-sidebar h2')).toContainText('胡首席')
    await expect(page).toHaveURL(/focus=REMP-02/)
  })

  test('真实数据看板：组织/制度/审批图表与明细；模拟账号隔离', async ({ page, browser, request }) => {
    const login = await request.post('/api/auth/login', {
      data: { username: 'dev_yu', password: 'Demo12345' },
    })
    const { token } = (await login.json()) as { token: string }
    const created = await request.post('/api/approvals', {
      headers: { Authorization: `Bearer ${token}` },
      data: {
        kind: 'travel_application',
        title: '看板E2E · 北京',
        fields: { destination: '北京', days: 2, reason: '看板E2E' },
        amount: 1200,
      },
    })
    const { id } = (await created.json()) as { id: string }
    await request.post(`/api/approvals/${id}/submit`, {
      headers: { Authorization: `Bearer ${token}` },
      data: {},
    })

    await loginUi(page, 'ceo_jiang')
    await page.goto('/dashboard')
    await expect(page.getByRole('heading', { name: '真实数据看板' })).toBeVisible()
    await expect(page.locator('.dashboard-kpi')).toHaveCount(6)
    await expect(page.locator('.dashboard-kpis')).toContainText('17')
    await expect(page.locator('.dashboard-card .chart-canvas').first()).toBeVisible()
    await expect(page.locator('.dashboard-table').first()).toContainText('技术部')
    await expect(page.locator('.dashboard-table').first()).toContainText('杜部长')
    await expect(page.locator('.dashboard-recent')).toContainText('看板E2E')

    const syntheticPage = await browser.newPage()
    await loginUi(syntheticPage, 'demo_boss')
    await syntheticPage.goto('/dashboard')
    await expect(syntheticPage.locator('.approval-synthetic-tip')).toContainText('模拟数据账号仅用于模拟数据问答')
    await expect(syntheticPage.locator('.dashboard-card')).toHaveCount(0)
    await syntheticPage.close()
  })
})
