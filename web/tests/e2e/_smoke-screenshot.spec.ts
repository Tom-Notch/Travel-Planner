import { test } from "@playwright/test";

test.skip(!!process.env.CI, "local smoke only");

test("snap home + key day expansions", async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.goto("/", { waitUntil: "networkidle" });
  await page.waitForTimeout(2500);
  await page.screenshot({ path: "/tmp/tp-home.png" });

  // Day 12: Pearl Harbor + Luau (long Kapolei drive)
  await page
    .locator("button")
    .filter({ hasText: /May 12/ })
    .first()
    .click();
  await page.waitForTimeout(800);
  await page.screenshot({ path: "/tmp/tp-day12.png" });

  // Day 14: North Shore circle (most-spread polyline)
  await page
    .locator("button")
    .filter({ hasText: /May 14/ })
    .first()
    .click();
  await page.waitForTimeout(800);
  await page.screenshot({ path: "/tmp/tp-day14.png" });

  // Day 11: Travel + arrive HNL (flight Item)
  await page
    .locator("button")
    .filter({ hasText: /May 11/ })
    .first()
    .click();
  await page.waitForTimeout(800);
  await page.screenshot({ path: "/tmp/tp-day11-flight.png" });
});
