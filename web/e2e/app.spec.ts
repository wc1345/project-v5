import { readFile } from 'node:fs/promises'
import { expect, test, type Page } from '@playwright/test'

async function loginAsBoss(page: Page) {
  await page.goto('/login')
  await expect(page.locator('.login-story')).toHaveCount(0)
  await page.locator('input').first().fill('demo_boss')
  await page.locator('input[type="password"]').fill('Demo12345')
  await page.getByRole('button', { name: /进入工作台/ }).click()
  await page.waitForURL('**/chat')
  await expect(page.getByRole('heading', { name: '今天想从数据里知道什么？' })).toBeVisible()
}

async function loginAs(page: Page, username: string) {
  await page.goto('/login')
  await page.locator('input').first().fill(username)
  await page.locator('input[type="password"]').fill('Demo12345')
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
    const chartLocator = page.locator('.answer-figure .chart-canvas')
    await chartLocator.scrollIntoViewIfNeeded()
    await page.waitForTimeout(900) // 等 ECharts 首帧动画结束再点击
    const chartBox = await chartLocator.boundingBox()
    expect(chartBox).toBeTruthy()
    // ECharts 网格左边距 46、右边距 18，5 个类别均分：点第一根柱（解决方案）的中心
    await page.mouse.click(
      chartBox!.x + 46 + (chartBox!.width - 64) / 10,
      chartBox!.y + chartBox!.height * 0.5,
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

  test('多会话历史：上方弹层新建、切换与刷新恢复', async ({ page }) => {
    await loginAsBoss(page)

    await askQuestion(page, '现在有多少在职员工')
    await expect(page.locator('.answer-headline').last()).toContainText('当前在职 148 人')

    await page.getByRole('button', { name: '历史对话' }).click()
    await page.getByRole('button', { name: '新对话' }).click()
    await expect(page.getByRole('heading', { name: '今天想从数据里知道什么？' })).toBeVisible()

    await askQuestion(page, 'Top 5 客户是谁')
    await expect(page.locator('.answer-headline').last()).toContainText('Top 5 客户合计贡献')

    await page.getByRole('button', { name: '历史对话' }).click()
    await expect(page.locator('.history-item')).toHaveCount(2)
    await page.locator('.history-open').filter({ hasText: '现在有多少在职员工' }).click()
    await expect(page.locator('.message-list .answer-headline')).toContainText('当前在职 148 人')
    await expect(page.locator('.message-list .answer-headline')).toHaveCount(1)

    await page.reload()
    await page.getByRole('button', { name: '历史对话' }).click()
    await expect(page.locator('.history-item')).toHaveCount(2)
    await page.keyboard.press('Escape')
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

  test('顶栏只保留账号，工作区与历史入口位于输入区上方，图谱为浅色主题', async ({ page }) => {
    await loginAs(page, 'ceo_jiang')
    await askRevenue(page)

    // 右上角仅保留账号按钮
    await expect(page.locator('.topbar-right .account-trigger')).toBeVisible()
    await expect(page.locator('.topbar-button')).toHaveCount(0)

    // 输入区上方功能条
    const toolbar = page.getByRole('toolbar', { name: '工作区功能' })
    await expect(toolbar).toBeVisible()
    for (const label of ['历史对话', '工作区', '真实看板', '待办', '审批中心', '发起申请', '制度检索']) {
      await expect(toolbar.getByRole('button', { name: new RegExp(label) })).toBeVisible()
    }

    // 工作区可从功能条打开并拉伸
    const rail = page.getByRole('separator', { name: '调整工作区宽度' })
    if (!(await rail.isVisible().catch(() => false))) {
      await toolbar.getByRole('button', { name: /工作区/ }).click()
    }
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

    // 历史对话为上方快捷弹层
    await page.getByRole('button', { name: '历史对话' }).click()
    await expect(page.locator('.history-popover-card')).toBeVisible()
    await page.keyboard.press('Escape')
    await expect(page.locator('.history-popover-card')).toHaveCount(0)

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

  test('账号菜单切换岗位账号、待办角标与审批中心通过链路', async ({ page }) => {
    await page.goto('/login')
    await page.locator('input').first().fill('demo_boss')
    await page.locator('input[type="password"]').fill('Demo12345')
    await page.getByRole('button', { name: /进入工作台/ }).click()
    await page.waitForURL('**/chat')

    // 模拟问答账号不展示审批/待办/制度检索（只保留历史对话与工作区）
    const syntheticToolbar = page.getByRole('toolbar', { name: '工作区功能' })
    await expect(syntheticToolbar.getByRole('button', { name: /历史对话/ })).toBeVisible()
    await expect(syntheticToolbar.getByRole('button', { name: /审批中心/ })).toHaveCount(0)
    await expect(syntheticToolbar.getByRole('button', { name: /制度检索/ })).toHaveCount(0)
    await expect(syntheticToolbar.getByRole('button', { name: /真实看板/ })).toHaveCount(0)

    // 账号菜单：真实企业 8 个岗位账号优先 + 模拟问答 4 个兼容账号
    await page.locator('.account-trigger').click()
    await expect(page.locator('.account-menu')).toBeVisible()
    await expect(page.locator('.account-switch-item')).toHaveCount(12)
    await expect(page.locator('.account-menu .demo-pill').first()).toContainText('模拟问答')
    await page.locator('.account-switch-item').filter({ hasText: '杜部长' }).click()

    // 待办角标只统计待审批；通知用小圆点区分
    await expect(page.locator('.function-btn.has-badge .fn-badge')).toHaveText('1')
    await page.getByRole('button', { name: /待办/ }).click()
    const drawer = page.locator('.side-drawer')
    await expect(drawer).toBeVisible()
    await expect(drawer).toContainText(/未读/)
    await page.getByRole('tab', { name: '通知' }).click()
    await expect(drawer.locator('.inbox-item')).toHaveCount(0)
    await page.getByRole('tab', { name: '待审批' }).click()
    await expect(drawer.locator('.inbox-item')).toHaveCount(1)
    await page.keyboard.press('Escape')
    await expect(drawer).toHaveCount(0)

    // 审批中心：通过 AP-20261224-0001，流转到 CEO
    await page.getByRole('button', { name: '审批中心' }).click()
    await expect(page).toHaveURL(/\/approvals/)
    await page.locator('.approval-card').filter({ hasText: 'AP-20261224-0001' }).click()
    await expect(page.locator('.approval-detail')).toContainText('出差申请')
    await page.locator('.decide-block textarea').fill('同意，按制度执行')
    await page.getByRole('button', { name: '通过' }).click()
    await expect(page.locator('.approval-message.success')).toContainText('已通过')
    await expect(page.locator('.step-item.current')).toContainText('蒋总')
  })

  test('普通账号无法通过 URL 查看他人申请详情', async ({ page }) => {
    await page.goto('/login')
    await page.locator('input').first().fill('demo_boss')
    await page.locator('input[type="password"]').fill('Demo12345')
    await page.getByRole('button', { name: /进入工作台/ }).click()
    await page.waitForURL('**/chat')
    await page.locator('.account-trigger').click()
    await page.locator('.account-switch-item').filter({ hasText: '余工程师' }).click()
    await page.goto('/approvals?id=AP-20261224-0004')
    await expect(page.locator('.approval-detail')).toHaveCount(0)
    await expect(page.locator('.detail-empty')).toContainText('无法查看该申请')
  })
})
