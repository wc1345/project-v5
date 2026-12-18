import { defineConfig } from '@playwright/test'

const webPort = Number(process.env.V5_REAL_WEB_PORT || 5175)
const apiTarget = process.env.V5_REAL_API_TARGET || 'http://127.0.0.1:8787'

// 真实模型问答 E2E：不启动 mock，Vite 直接代理到真实 agent API（8787）。
// 建议用 `npm run e2e:real` 启动（会先检查/拉起 MCP 8765 与 API 8787）。
export default defineConfig({
  testDir: './e2e-real',
  timeout: 240_000,
  expect: { timeout: 90_000 },
  fullyParallel: false,
  workers: 1,
  retries: 0,
  reporter: [['list']],
  use: {
    baseURL: `http://127.0.0.1:${webPort}`,
    channel: process.env.PW_CHANNEL || 'msedge',
    headless: true,
    acceptDownloads: true,
    viewport: { width: 1440, height: 1000 },
    trace: 'retain-on-failure',
    screenshot: 'only-on-failure',
  },
  webServer: [
    {
      command: 'npm run dev -- --bypass-lock',
      url: `http://127.0.0.1:${webPort}/login`,
      reuseExistingServer: true,
      timeout: 30_000,
      env: {
        V5_WEB_PORT: String(webPort),
        V5_API_TARGET: apiTarget,
      },
    },
  ],
})
