import { defineConfig } from '@playwright/test';

// Host-side only, against the live Caddy vhosts. Both dirs are mandatory so a run can never
// write into the repo or mix results with another run.
const resultsDir = process.env.ALLURE_RESULTS_DIR;
if (!resultsDir) throw new Error('ALLURE_RESULTS_DIR is not set — use scripts/e2e.ps1 or npm run e2e:web');
const outputDir = process.env.PLAYWRIGHT_OUTPUT_DIR ?? 'D:/lab-data/reports/e2e/manual/test-results';

export default defineConfig({
  testDir: './tests/web',
  outputDir,
  timeout: 30_000,
  expect: { timeout: 10_000 },
  // one retry mirrors the change gate, which retries a vhost probe once for known Caddy blips
  retries: 1,
  workers: 1,
  reporter: [['list'], ['allure-playwright', { resultsDir }]],
  use: {
    // browser contexts cannot read the lab's internal CA (NODE_EXTRA_CA_CERTS is Node-only);
    // the vhost tests verify the real chain themselves via node:https + root.crt.
    ignoreHTTPSErrors: true,
    baseURL: 'https://lab.internal',
    trace: 'retain-on-failure',
  },
});
