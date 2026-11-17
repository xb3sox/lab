import { test, expect } from '@playwright/test';
import https from 'node:https';
import fs from 'node:fs';

// Same expectations as scripts/selftest.ps1 step (e) — exact codes, so an auth regression
// (a gated vhost becoming world-open) fails here too.
// These requests use node:https with the lab CA on purpose: Playwright's `request` fixture inherits
// `ignoreHTTPSErrors` from `use`, which would make the TLS check meaningless.
const CA_FILE = 'D:\\lab-data\\exports\\root.crt';
const vhosts: { host: string; code: number }[] = [
  { host: 'lab.internal', code: 200 },
  { host: 'kuma.lab.internal', code: 302 },
  { host: 'vault.lab.internal', code: 200 },
  { host: 'n8n.lab.internal', code: 200 },
  { host: 'factory.lab.internal', code: 401 },
  { host: 'postiz.lab.internal', code: 307 },
  { host: 'llm.lab.internal', code: 401 },
  { host: 'comfy.lab.internal', code: 401 },
  { host: 'twenty.lab.internal', code: 200 },
  { host: 'search.lab.internal', code: 200 },
  { host: 'stats.lab.internal', code: 200 },
  { host: 'watch.lab.internal', code: 200 },
  { host: 'chat.lab.internal', code: 200 },
];

function statusOf(host: string): Promise<number> {
  return new Promise((resolve, reject) => {
    const req = https.request(
      {
        host,
        port: 443,
        path: '/',
        method: 'GET',
        ca: fs.readFileSync(CA_FILE),
        servername: host, // SNI: Caddy picks the site by SNI, not by Host
        timeout: 20_000,
        headers: { Host: host },
      },
      (res) => {
        res.resume();
        resolve(res.statusCode ?? 0);
      },
    );
    req.on('timeout', () => req.destroy(new Error(`${host}: timeout`)));
    req.on('error', reject);
    req.end();
  });
}

for (const { host, code } of vhosts) {
  test(`vhost ${host} => ${code} (CA verified)`, async () => {
    expect(await statusOf(host), `${host} status`).toBe(code);
  });
}

test('lab landing page renders', async ({ page }) => {
  const res = await page.goto('https://lab.internal/');
  expect(res?.status()).toBe(200);
  await expect(page.locator('h1')).toHaveText(/lab/i);
  expect(await page.locator('a.card').count()).toBeGreaterThan(5);
});
