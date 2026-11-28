import { defineConfig, devices } from '@playwright/test';

export default defineConfig({
  testDir: './tests/e2e',
  // Keep a single worker: the default target is the live shop, and parallel
  // browsers cause congestion/timeouts on its shared origin.
  fullyParallel: false,
  forbidOnly: !!process.env.CI,
  retries: process.env.CI ? 2 : 0,
  workers: 1,
  reporter: 'html',
  use: {
    baseURL: process.env.E2E_BASE_URL || 'https://malaikanest.com',
    // This sandbox routes HTTPS through an intercepting proxy whose CA is not
    // in Chromium's store. Ignore only the local test browser's cert check;
    // the application's own TLS/HSTS settings are unchanged.
    ignoreHTTPSErrors: true,
    trace: 'on-first-retry',
  },
  projects: [
    {
      name: 'chromium',
      use: { ...devices['Desktop Chrome'] },
    },
  ],
});
