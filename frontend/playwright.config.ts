import { defineConfig } from "@playwright/test";

/**
 * 浏览器端到端测试（RELEASE_CHECKLIST §2.4 的自动化版本）。
 *
 * 前置条件：后端 API(8000) + Celery worker + PostgreSQL + Redis 已在运行。
 * 本配置只负责起 Vite(5173)；后端由 globalSetup 探测，不可达则整组失败并明确提示。
 *
 *   npx playwright test            # headless
 *   npx playwright test --headed   # 调试
 *
 * 登录只做一次（auth.setup.ts → storageState），避免 5 次/5 分钟登录限流。
 */
export default defineConfig({
  testDir: "./e2e",
  globalSetup: "./e2e/global-setup.ts",
  timeout: 90_000,
  expect: { timeout: 15_000 },
  retries: 0,
  workers: 1, // 共用同一后端与数据库，串行
  reporter: [["list"]],
  use: {
    baseURL: "http://localhost:5173",
    headless: true,
    // 固定 zh-CN：应用按 navigator.language 自动选语言，Chromium 默认 en-US 会让
    // 所有中文选择器失效（首次运行即暴露）。测试断言以中文文案为准。
    locale: "zh-CN",
    viewport: { width: 1400, height: 900 },
    screenshot: "only-on-failure",
    trace: "retain-on-failure",
    actionTimeout: 15_000,
  },
  // 不用 storageState 共享会话：后端 refresh 走 token rotation，保存的 token 第一条用过即失效。
  // 每条测试开头 apiLogin(context) 注入 cookie；两个账号分摊限流，globalSetup 预清。
  projects: [{ name: "e2e", testMatch: /\.spec\.ts/ }],
  webServer: {
    command: "npm run dev",
    url: "http://localhost:5173",
    reuseExistingServer: true,
    timeout: 60_000,
  },
});
