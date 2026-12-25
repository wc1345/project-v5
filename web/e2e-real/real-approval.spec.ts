import { expect, test, type APIRequestContext, type Page } from '@playwright/test'

/**
 * 真实企业域审批 E2E：
 *  - 对话内审批草稿卡片 + 确认提交（真实 LLM/MCP → approval_create_draft → approval_submit）
 *  - 审批中心真实附件上传（独立库 v5_real.approval_attachment）
 *  - 胡首席（sci_hu）全局审批可见 + 审计/A2A 持久化
 *  - 田顾问（adv_tian）不参与审批链、不可看全部申请与审计，但可查真实制度
 *
 * 运行：在有 8787 experience + 8771 MCP 的前提下：
 *   cd web && npx playwright test -c playwright.real.config.ts e2e-real/real-approval.spec.ts
 */

async function loginUi(page: Page, uid: string) {
  await page.goto('/login')
  await page.locator('.login-card input').first().fill(uid)
  await page.locator('.login-card input[type="password"]').fill('Demo12345')
  await page.getByRole('button', { name: /进入工作台/ }).click()
  await page.waitForURL('**/chat')
  await expect(page.getByRole('heading', { name: '今天想从数据里知道什么？' })).toBeVisible()
}

async function apiLogin(request: APIRequestContext, uid: string): Promise<string> {
  const res = await request.post('/api/auth/login', {
    data: { username: uid, password: 'Demo12345' },
  })
  expect(res.ok()).toBeTruthy()
  const body = (await res.json()) as { token?: string }
  expect(body.token).toBeTruthy()
  return String(body.token)
}

test.describe.configure({ mode: 'serial' })

test.describe('真实企业域审批 E2E', () => {
  test('对话内审批草稿卡片：生成草稿 → 确认提交 → 审批中心可见', async ({ page }) => {
    await loginUi(page, 'dev_yu')
    const input = page.locator('#v5-input')
    await input.fill('我要去北京出差3天，事由是客户现场交付，预计费用3000元')
    await input.press('Enter')

    const card = page.locator('.approval-draft-card')
    await expect(card).toBeVisible({ timeout: 220_000 })
    await expect(card).toContainText(/出差申请/)
    await expect(card).toContainText('杜部长')
    await expect(card).toContainText('蒋总')
    const headText = await card.locator('.draft-head small').innerText()
    const idMatch = headText.match(/AP-\d{8}-\d{4}/)
    expect(idMatch).toBeTruthy()
    const id = idMatch![0]

    // 草稿卡片可直接补填缺失字段（出发/返回日期），再确认提交
    await card.getByLabel('出发日期').fill('2026-12-26')
    await card.getByLabel('返回日期').fill('2026-12-28')
    await card.getByRole('button', { name: '确认提交' }).click()
    await expect(card.locator('.draft-status')).toContainText('已提交审批中', { timeout: 20_000 })
    await expect(card.locator('.draft-message.success')).toContainText('草稿已提交')

    await page.goto(`/approvals?id=${id}`)
    await expect(page.locator('.approval-detail h2')).toContainText(/出差申请/)
    await expect(page.locator('.approval-detail')).toContainText(id)
    await expect(page.locator('.step-item').first()).toContainText('杜部长')
    await expect(page.locator('.step-item').last()).toContainText('蒋总')
  })

  test('真实附件上传：申请人在审批中心补充资料', async ({ page, request }) => {
    const token = await apiLogin(request, 'dev_yu')
    const created = await request.post('/api/approvals', {
      headers: { Authorization: `Bearer ${token}` },
      data: {
        kind: 'travel_application',
        title: 'E2E 附件测试 · 杭州',
        fields: { destination: '杭州', days: 2, reason: 'E2E 附件测试', start: '2026-12-26', end: '2026-12-27' },
        amount: 1200,
      },
    })
    expect(created.ok()).toBeTruthy()
    const { id } = (await created.json()) as { id: string }

    await loginUi(page, 'dev_yu')
    await page.goto(`/approvals?id=${id}`)
    await expect(page.locator('.approval-detail h2')).toContainText('E2E 附件测试')

    await page.getByLabel('附件名称').fill('出差申请单')
    await page.getByRole('button', { name: '添加', exact: true }).click()
    await expect(page.locator('.attachment-list')).toContainText('出差申请单')

    await page.locator('input[type="file"]').setInputFiles({
      name: '行程单.pdf',
      mimeType: 'application/pdf',
      buffer: Buffer.from('demo pdf'),
    })
    await expect(page.locator('.attachment-list')).toContainText('行程单.pdf')

    // 清理本次测试草稿
    const cancel = await request.post(`/api/approvals/${id}/cancel`, {
      headers: { Authorization: `Bearer ${token}` },
      data: {},
    })
    expect(cancel.ok()).toBeTruthy()
  })

  test('胡首席全局审批/审计 A2A；田顾问不参与审批且受权限限制', async ({ page, browser, request }) => {
    const token = await apiLogin(request, 'dev_yu')
    const created = await request.post('/api/approvals', {
      headers: { Authorization: `Bearer ${token}` },
      data: {
        kind: 'travel_application',
        title: 'E2E 审批链路 · 成都',
        fields: { destination: '成都', days: 1, reason: 'E2E 审批链路', start: '2026-12-26', end: '2026-12-27' },
        amount: 800,
      },
    })
    const { id } = (await created.json()) as { id: string }
    const submitted = await request.post(`/api/approvals/${id}/submit`, {
      headers: { Authorization: `Bearer ${token}` },
      data: {},
    })
    expect(submitted.ok()).toBeTruthy()

    // 胡首席（与蒋总权限一致）：全部申请可见 + 审计/A2A 抽屉有真实数据
    await loginUi(page, 'sci_hu')
    await page.goto('/approvals')
    await expect(page.getByRole('tab', { name: '全部' })).toBeVisible()
    await page.getByRole('tab', { name: '全部' }).click()
    await expect(page.locator('.approval-card').filter({ hasText: id })).toBeVisible()

    await page.goto('/chat')
    await page.getByRole('button', { name: /审计 \/ A2A/ }).click()
    const drawer = page.locator('.side-drawer')
    await expect(drawer).toBeVisible()
    await expect(drawer.locator('.audit-item').first()).toBeVisible()
    await page.getByRole('tab', { name: /A2A 消息/ }).click()
    await expect(drawer.locator('.a2a-item').first()).toBeVisible()
    await page.keyboard.press('Escape')

    // 田顾问：不参与审批链，也看不到别人的申请与审计；仍可查真实制度
    const huToken = await apiLogin(request, 'adv_tian')
    const allRes = await request.get('/api/approvals?box=all', {
      headers: { Authorization: `Bearer ${huToken}` },
    })
    expect(allRes.status()).toBe(403)
    const auditRes = await request.get('/api/audit', {
      headers: { Authorization: `Bearer ${huToken}` },
    })
    expect(auditRes.status()).toBe(403)
    const policyRes = await request.get('/api/policies/search?q=差旅住宿', {
      headers: { Authorization: `Bearer ${huToken}` },
    })
    expect(policyRes.ok()).toBeTruthy()

    const tianPage = await browser.newPage()
    await loginUi(tianPage, 'adv_tian')
    await tianPage.goto('/approvals')
    await expect(tianPage.getByRole('tab', { name: '全部' })).toHaveCount(0)
    await expect(tianPage.locator('.approval-card').filter({ hasText: id })).toHaveCount(0)
    await tianPage.goto('/chat')
    await expect(tianPage.getByRole('button', { name: /审计 \/ A2A/ })).toHaveCount(0)
    await tianPage.close()
  })
})
