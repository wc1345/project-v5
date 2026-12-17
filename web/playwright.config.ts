import { defineConfig } from '@playwright/test'

const mockPort = Number(process.env.V5_MOCK_PORT || 8797)
const webPort = Number(process.env.V5_WEB_PORT || 5174)

export default defineConfig({
  testDir: './e2e',
  timeout: 60_000,
  expect: { timeout: 12_000 },
  fullyParallel: false,
  workers: 1,
  reporter: [['list']],
  use: {
    baseURL: `http://127.0.0.1:${webPort}`,
    channel: process.env.PW_CHANNEL || 'msedge',
    headless: true,
    acceptDownloads: true,
    viewport: { width: 1440, height: 1000 },
    trace: 'retain-on-failure',
  },
  webServer: [
    {
      command: 'node mock/server.mjs',
      url: `http://127.0.0.1:${mockPort}/api/health`,
      reuseExistingServer: true,
      timeout: 30_000,
      env: { V5_MOCK_PORT: String(mockPort), V5_MOCK_LOG: '0' },
    },
    {
      command: 'npm run dev -- --bypass-lock',
      url: `http://127.0.0.1:${webPort}`,
      reuseExistingServer: true,
      timeout: 30_000,
      env: {
        V5_WEB_PORT: String(webPort),
        V5_API_TARGET: `http://127.0.0.1:${mockPort}`,
      },
    },
  ],
})
