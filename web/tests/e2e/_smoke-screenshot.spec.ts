import { test } from '@playwright/test';

// Local-only proof: open the dev server, screenshot, click May 12, screenshot.
// Not part of CI (filename starts with _).
test.skip(({}, ti) => process.env.CI != null, 'local smoke only');

test('snap home + day 12 expanded', async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.goto('/', { waitUntil: 'networkidle' });
  await page.waitForTimeout(2000);
  await page.screenshot({ path: '/tmp/tp-home.png', fullPage: false });

  // expand May 12
  await page
    .locator('button')
    .filter({ hasText: /May 12/ })
    .first()
    .click();
  await page.waitForTimeout(700);
  await page.screenshot({ path: '/tmp/tp-day12.png', fullPage: false });
});
