// Copyright 2025 IBM Corp.
// Licensed under the Apache License, Version 2.0

import { defineConfig, devices } from '@playwright/test';

// The Vite dev server's port (vite.config.ts), not Vite's 5173 default.
const DEV_SERVER_URL = `http://localhost:${process.env.VITE_UI_PORT || '8002'}`;

/**
 * See https://playwright.dev/docs/test-configuration.
 */
export default defineConfig({
  testDir: './e2e',
  /* Run tests in files in parallel */
  fullyParallel: true,
  /* Fail the build on CI if you accidentally left test.only in the source code. */
  forbidOnly: !!process.env.CI,
  /* Retry on CI only */
  retries: process.env.CI ? 2 : 0,
  /* Opt out of parallel tests on CI. */
  workers: process.env.CI ? 1 : undefined,
  /* Reporter to use. See https://playwright.dev/docs/test-reporters */
  reporter: 'html',
  /* Shared settings for all the projects below. See https://playwright.dev/docs/api/class-testoptions. */
  use: {
    /* Base URL to use in actions like `await page.goto('/')`. The UI lives
     * under /ui. PLAYWRIGHT_BASE_URL points the specs at an already running
     * store instead (e.g. http://localhost:8000, which serves the built UI). */
    baseURL: process.env.PLAYWRIGHT_BASE_URL || DEV_SERVER_URL,
    /* Collect trace when retrying the failed test. See https://playwright.dev/docs/trace-viewer */
    trace: 'on-first-retry',
    screenshot: 'only-on-failure',
  },

  /* Configure projects for major browsers */
  projects: [
    {
      name: 'chromium',
      use: { ...devices['Desktop Chrome'] },
    },
  ],

  /* Run the Vite dev server (it proxies the API to the store on port 8000)
   * unless the specs target a running store. */
  webServer: process.env.PLAYWRIGHT_BASE_URL
    ? undefined
    : {
        command: 'npm run dev',
        url: `${DEV_SERVER_URL}/ui/`,
        reuseExistingServer: !process.env.CI,
        timeout: 120 * 1000,
      },
});
