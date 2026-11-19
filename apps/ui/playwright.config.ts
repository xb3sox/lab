import { defineConfig } from "@playwright/test"

export default defineConfig({
  testDir: "./tests",
  forbidOnly: !!process.env.CI,
  retries: process.env.CI ? 1 : 0,
  reporter: "list",
  use: {
    baseURL: "http://localhost:5174",
    colorScheme: "light",
    trace: "on-first-retry",
  },
  webServer: {
    command: "npm run dev -- --port 5174 --strictPort",
    url: "http://localhost:5174",
    // CI must own the server it tests; locally reuse a running one for speed.
    reuseExistingServer: !process.env.CI,
    timeout: 120000,
  },
})
