import { defineConfig } from '@playwright/test'
export default defineConfig({
  testDir: './tests',
  workers: 1,
  timeout: 60000,
  expect: { timeout: 12000 },
  use: {
    actionTimeout: 8000,
    baseURL: 'http://127.0.0.1:5189',
    channel: process.env.BROWSER_CHANNEL || 'chrome',
    viewport: { width: 1440, height: 940 },
    screenshot: 'only-on-failure',
  },
  webServer: {
    command: 'npm run build && npm run preview -- --host 127.0.0.1 --port 5189 --strictPort',
    stdout: 'pipe',
    url: 'http://127.0.0.1:5189',
    reuseExistingServer: false,
  },
})
