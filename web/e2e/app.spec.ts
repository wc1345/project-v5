import { readFile } from 'node:fs/promises'
import { expect, test, type Page } from '@playwright/test'

async function loginAsBoss(page: Page) {
  await page.goto('/login')
  await page.getByRole('button', { name: /进入工作台/ }).click()
  await page.waitForURL('**/chat')
  await expect(page.getByRole('heading', { name: '今天想从数据里知道什么？' })).toBeVisible()
}

async function askQuestion(page: Page, question: string) {
  const input = page.locator('#v5-input')
  await input.fill(question)
  await input.press('Enter')
}

async function askRevenue(page: Page) {
  await askQuestion(page, '2026 Q3 各产品线营收')
  await expect(page.locator('.answer-headline').last()).toContainText('2026 Q3 营收')
  await expect(page.locator('.openui-streaming-placeholder')).toHaveCount(0, { timeout: 20_000 })
  await expect(page.locator('.openui-blocks')).toHaveCount(1)
}

test.describe('V5 体验层 P3', () => {
  test('OpenUI 答案、引用点击与图表联动过滤', async ({ page }) => {
    await loginAsBoss(page)
    await askRevenue(page)

    await expect(page.locator('.answer-headline').last()).toContainText('4,964.5 万元')
    await expect(page.locator('.answer .metric-card')).toHaveCount(3)
    await expect(page.locator('.answer .cite-chip').first()).toBeVisible()

    await page.locator('.answer .cite-chip').first().click()
    await expect(page.locator('.workbench-tabs button.active')).toContainText('来源')
    await expect(page.locator('.source-item')).toHaveCount(3)

    // 直接点击 ECharts 画布中的第一根柱（解决方案），验证画布点击也能联动
    const chartBox = await page.locator('.answer-figure .chart-canvas').boundingBox()
    expect(chartBox).toBeTruthy()
    await page.mouse.click(
      chartBox!.x + chartBox!.width * 0.17,
      chartBox!.y + chartBox!.height * 0.58,
    )
    await expect(page.locator('.answer .filter-bar')).toContainText('解决方案')
    await page.locator('.answer .filter-clear').click()
    await expect(page.locator('.answer .filter-bar')).toHaveCount(0)

    const categoryGroup = page.locator('.answer-figure .chart-categories')
    await expect(categoryGroup).toHaveAttribute('role', 'group')
    const solution = categoryGroup.getByRole('button', { name: /解决方案/ })
    await solution.click()

    await expect(solution).toHaveAttribute('aria-pressed', 'true')
    await expect(page.locator('.answer .filter-bar')).toContainText('解决方案')
    await expect(page.locator('.answer-figure .chart-filter-result')).toContainText('解决方案')
    await expect(page.locator('.answer-figure .chart-filter-result')).toContainText('1886.5')
    await expect(page.locator('.workbench-filter')).toContainText('解决方案')

    await page.locator('.filter-clear').first().click()
    await expect(page.locator('.answer .filter-bar')).toHaveCount(0)
    await expect(page.locator('.answer .chart-filter-result')).toHaveCount(0)
  })

  test('多会话历史：新建、切换与刷新恢复', async ({ page }) => {
    await loginAsBoss(page)

    await askQuestion(page, '现在有多少在职员工')
    await expect(page.locator('.answer-headline').last()).toContainText('当前在职 148 人')

    await page.getByRole('button', { name: '新对话' }).click()
    await expect(page.getByRole('heading', { name: '今天想从数据里知道什么？' })).toBeVisible()

    await askQuestion(page, 'Top 5 客户是谁')
    await expect(page.locator('.answer-headline').last()).toContainText('Top 5 客户合计贡献')

    await expect(page.locator('.session-item')).toHaveCount(2)
    await page.locator('.session-open').filter({ hasText: '现在有多少在职员工' }).click()
    await expect(page.locator('.message-list .answer-headline')).toContainText('当前在职 148 人')
    await expect(page.locator('.message-list .answer-headline')).toHaveCount(1)

    await page.reload()
    await expect(page.locator('.session-item')).toHaveCount(2)
    await expect(page.locator('.answer-headline')).toContainText('当前在职 148 人')
  })

  test('答案导出 Markdown 与 JSON', async ({ page }) => {
    await loginAsBoss(page)
    await askRevenue(page)

    const exportMenu = page.locator('.answer .export-menu')
    await exportMenu.locator('summary').click()
    const [markdown] = await Promise.all([
      page.waitForEvent('download'),
      page.getByRole('menuitem', { name: /Markdown/ }).click(),
    ])
    expect(markdown.suggestedFilename()).toMatch(/\.md$/)
    const markdownPath = await markdown.path()
    expect(markdownPath).toBeTruthy()
    const markdownText = await readFile(markdownPath!, 'utf8')
    expect(markdownText).toContain('2026 Q3 营收')
    expect(markdownText).toContain('## 引用')
    expect(markdownText).toContain('解决方案')

    await exportMenu.locator('summary').click()
    const [json] = await Promise.all([
      page.waitForEvent('download'),
      page.getByRole('menuitem', { name: /JSON/ }).click(),
    ])
    const jsonPath = await json.path()
    expect(json.suggestedFilename()).toMatch(/\.json$/)
    expect(jsonPath).toBeTruthy()
    const parsed = JSON.parse(await readFile(jsonPath!, 'utf8')) as { blocks: { type: string }[] }
    expect(parsed.blocks.some((block) => block.type === 'chart')).toBe(true)
  })

  test('键盘跳转、aria-live、图表语义与分类按钮', async ({ page }) => {
    await loginAsBoss(page)
    await page.evaluate(() => (document.activeElement as HTMLElement | null)?.blur())
    await page.keyboard.press('Tab')
    await expect(page.locator(':focus')).toHaveClass(/skip-link/)

    await askRevenue(page)
    await expect(page.locator('.answer-figure [role="img"]')).toHaveAttribute(
      'aria-label',
      /2026 Q3 分产品线营收/,
    )
    await expect(page.locator('.answer-figure table.sr-only caption')).toContainText(
      '2026 Q3 分产品线营收',
    )
    await expect(page.locator('.answer-figure .chart-categories')).toHaveAttribute(
      'aria-label',
      /分类筛选/,
    )
    await expect(page.locator('[aria-live="polite"]')).not.toHaveCount(0)
    await expect(page.locator('.skip-link')).toHaveCount(1)
  })
})
