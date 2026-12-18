import { readFile } from 'node:fs/promises'
import { expect, test, type Page } from '@playwright/test'

async function loginAsBoss(page: Page) {
  await page.goto('/login')
  await expect(page.locator('.login-story')).toHaveCount(0)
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

  test('工作区与对话历史可双向拉伸，知识图谱为浅色主题', async ({ page }) => {
    await loginAsBoss(page)
    await askRevenue(page)

    const rail = page.getByRole('separator', { name: '调整工作区宽度' })
    await expect(rail).toBeVisible()
    const railBefore = await page.locator('.workbench-shell').boundingBox()
    expect(railBefore).toBeTruthy()
    const railHandle = await rail.boundingBox()
    expect(railHandle).toBeTruthy()
    await page.mouse.move(railHandle!.x + railHandle!.width / 2, railHandle!.y + railHandle!.height / 2)
    await page.mouse.down()
    await page.mouse.move(railHandle!.x - 180, railHandle!.y + railHandle!.height / 2, { steps: 6 })
    await page.mouse.up()
    const railWider = await page.locator('.workbench-shell').boundingBox()
    expect(railWider!.width).toBeGreaterThan(railBefore!.width + 100)

    const railHandle2 = await rail.boundingBox()
    await page.mouse.move(railHandle2!.x + railHandle2!.width / 2, railHandle2!.y + railHandle2!.height / 2)
    await page.mouse.down()
    await page.mouse.move(railHandle2!.x + 320, railHandle2!.y + railHandle2!.height / 2, { steps: 6 })
    await page.mouse.up()
    const railNarrower = await page.locator('.workbench-shell').boundingBox()
    expect(railNarrower!.width).toBeLessThan(railWider!.width - 200)

    const sidebarHandle = page.getByRole('separator', { name: '调整对话历史宽度' })
    await expect(sidebarHandle).toBeVisible()
    const sidebarBefore = await page.locator('.session-sidebar').boundingBox()
    const sideBox = await sidebarHandle.boundingBox()
    expect(sidebarBefore).toBeTruthy()
    expect(sideBox).toBeTruthy()
    await page.mouse.move(sideBox!.x + sideBox!.width / 2, sideBox!.y + sideBox!.height / 2)
    await page.mouse.down()
    await page.mouse.move(sideBox!.x + 90, sideBox!.y + sideBox!.height / 2, { steps: 5 })
    await page.mouse.up()
    const sidebarAfter = await page.locator('.session-sidebar').boundingBox()
    expect(sidebarAfter!.width).toBeGreaterThan(sidebarBefore!.width + 60)

    await page.goto('/graph?focus=字节跳动&depth=auto')
    await expect(page.locator('.graph-page')).toBeVisible()
    const graphColors = await page.locator('.graph-page').evaluate((el) => {
      const pageStyle = getComputedStyle(el)
      const side = el.querySelector('.graph-sidebar') as HTMLElement | null
      return {
        pageColor: pageStyle.color,
        sidebarBg: side ? getComputedStyle(side).backgroundColor : '',
      }
    })
    expect(graphColors.pageColor).toBe('rgb(21, 24, 29)')
    expect(graphColors.sidebarBg).not.toBe('rgb(17, 24, 23)')
  })

  test('工作区图谱支持节点跳转入口与全屏延续当前中心', async ({ page }) => {
    await loginAsBoss(page)
    await askRevenue(page)
    await page.getByRole('tab', { name: /图谱/ }).click()
    await expect(page.locator('.graph-panel .graph-canvas canvas')).toBeVisible()
    await expect(page.locator('.graph-panel')).toContainText(/个节点/)
    await page.locator('.graph-panel').getByRole('button', { name: '全屏' }).click()
    await expect(page).toHaveURL(/\/graph\?focus=/)
    await expect(page.locator('.graph-page')).toBeVisible()
  })
})
