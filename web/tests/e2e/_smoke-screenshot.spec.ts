import { test } from "@playwright/test";

test.skip(!!process.env.CI, "local smoke only");

test("snap home + several day expansions", async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.goto("/", { waitUntil: "networkidle" });
  await page.waitForTimeout(2500);
  await page.screenshot({ path: "/tmp/tp-home.png" });

  // Day 11 — flight + arrival (world view)
  await page
    .locator("button")
    .filter({ hasText: /May 11/ })
    .first()
    .click();
  await page.waitForTimeout(1000);
  await page.screenshot({ path: "/tmp/tp-day11.png" });

  // Day 12 — Pearl Harbor + Mauka Warriors Luau (long Kapolei drive)
  await page
    .locator("button")
    .filter({ hasText: /May 12/ })
    .first()
    .click();
  await page.waitForTimeout(1000);
  await page.screenshot({ path: "/tmp/tp-day12.png" });

  // Day 14 — North Shore circle (biggest polyline)
  await page
    .locator("button")
    .filter({ hasText: /May 14/ })
    .first()
    .click();
  await page.waitForTimeout(1000);
  await page.screenshot({ path: "/tmp/tp-day14.png" });

  // Day 17 — depart with two split flights (user PIT, parents HKG)
  await page
    .locator("button")
    .filter({ hasText: /May 17/ })
    .first()
    .click();
  await page.waitForTimeout(1000);
  await page.screenshot({ path: "/tmp/tp-day17.png" });
});
