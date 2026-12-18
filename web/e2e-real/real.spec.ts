import { expect, test, type Locator, type Page } from '@playwright/test'

/**
 * 真实模型问答端到端回归（不使用 web/mock）。
 * 依赖：MCP 8765 + agent API 8787 + 本地 LLM 配置（项目根 .env）。
 * 运行：cd web && npm run e2e:real
 */

async function loginAs(page: Page, roleLabel: '老板' | '销售' | '研发' | '行政') {
  await page.goto('/login')
  if (roleLabel !== '老板') {
    await page.getByRole('button', { name: new RegExp(`^${roleLabel}`) }).click()
  }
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

async function traceTools(answer: Locator): Promise<string> {
  await answer.locator('.debug-details summary').click()
  const body = answer.locator('.debug-details .debug-body')
  await expect(body).toBeVisible()
  return (await body.innerText()).toLowerCase()
}

test.describe('真实模型问答 E2E（真实 agent API + 真实 LLM）', () => {
  test('老板指标问答：分产品线营收走真实指标工具并带来源与图表', async ({ page }) => {
    await loginAs(page, '老板')
    const answer = await askAndWait(page, '2026 Q3 各产品线营收是多少？')

    await expect(answer.locator('.answer-headline').first()).toContainText(/4,964\.5|4964\.5|分产品线/)
    await expect(answer.locator('.cite-chip').first()).toBeVisible()
    await expect(answer.locator('.answer-figure, .answer-table').first()).toBeVisible()
    // 回答不能只有一行标题：必须带说明段落（2 句以上，而不是空的/单句）
    const paragraphs = await answer.locator('.answer-paragraph').allInnerTexts()
    const detail = paragraphs.filter(
      (text) => !/^(倾向|反向|依据)：/.test(text.trim()),
    )
    expect(detail.join('').trim().length).toBeGreaterThan(50)
    const trace = await traceTools(answer)
    expect(trace).toMatch(/ask/)
    await expect(answer.locator('.answer-status')).not.toContainText('权限不足')
  })

  test('老板判断类工具：verify 重算 + assess/compare 横向对照', async ({ page }) => {
    await loginAs(page, '老板')
    const verifyAnswer = await askAndWait(
      page,
      '请用 verify 工具核对：2026 Q3 营业收入 4,964.5 万元，metric 用 revenue_by_line。',
    )
    const verifyTrace = await traceTools(verifyAnswer)
    expect(verifyTrace).toContain('verify')
    await expect(verifyAnswer.locator('.answer-headline').first()).toContainText(/4,964\.5|4964\.5|一致|对上/)
    await expect(verifyAnswer.locator('.answer-status')).toContainText('已核验')

    await page.getByRole('button', { name: '新对话' }).click()
    const judgeAnswer = await askAndWait(
      page,
      '请先 assess 字节跳动，再用 compare 对比字节跳动和美团（dimension 用 tier），告诉我两边分别是什么。',
    )
    const judgeTrace = await traceTools(judgeAnswer)
    expect(judgeTrace).toMatch(/assess|compare|profile/)
    await expect(judgeAnswer.locator('.answer-headline').first()).not.toBeEmpty()
    await expect(judgeAnswer.locator('.cite-chip').first()).toBeVisible()
  })

  test('销售个人账号：本人合同状态分布按行级范围返回', async ({ page }) => {
    await loginAs(page, '销售')
    const answer = await askAndWait(page, '我名下合同状态分布')

    await expect(answer.locator('.answer-headline').first()).toContainText(/8|合同/)
    await expect(answer.locator('.answer-status')).not.toContainText('权限不足')
    await expect(answer.locator('.cite-chip').first()).toBeVisible()
    const trace = await traceTools(answer)
    expect(trace).toMatch(/ask/)
  })

  test('知识图谱：自动深度、三跳与点击节点下钻', async ({ page }) => {
    await loginAs(page, '老板')
    await page.goto('/graph?focus=字节跳动&depth=auto')
    await expect(page.locator('.graph-sidebar h2')).toContainText('字节跳动')
    await expect(page.locator('.graph-toolbar-hint')).toContainText('自动')
    await expect(page.locator('.graph-toolbar-hint')).toContainText('节点')

    await page.getByRole('button', { name: '3 跳' }).click()
    await expect(page).toHaveURL(/depth=3/)
    await expect(page.locator('.graph-toolbar-hint')).toContainText('3 跳')
    await expect(page.locator('.graph-toolbar-hint')).toContainText('布局：径向')

    const before = await page.locator('.graph-sidebar h2').innerText()
    const box = await page.locator('.graph-canvas').boundingBox()
    expect(box).toBeTruthy()
    // 径向布局：中心节点在画布中心，第一个 1 跳节点在中心正上方（ECharts 自适应缩放后约 210px）
    await page.mouse.click(box!.x + box!.width / 2, box!.y + box!.height / 2 - 210)
    await expect(page.locator('.graph-sidebar h2')).not.toHaveText(before, { timeout: 20_000 })
    await expect(page).toHaveURL(/focus=/)
    await expect(page.locator('.graph-toolbar-hint')).toContainText('节点')
  })
})
