import { test } from "@playwright/test";

import { activeTrip, dayButton, titledDays } from "./active-trip";

test.skip(!!process.env.CI, "local smoke only");

// Days of the active plan to expand and capture after the home view.
const DAYS_TO_CAPTURE = 4;

test("snap home + several day expansions", async ({ page }) => {
  const trip = await activeTrip(page);
  await page.setViewportSize({ width: 1440, height: 900 });
  // /api/events keeps a live-update stream open, so the network never idles.
  await page.goto("/", { waitUntil: "load" });
  await page.waitForTimeout(2500);
  await page.screenshot({ path: "/tmp/tp-home.png" });

  const days = trip === null ? [] : titledDays(trip);
  for (const day of days.slice(0, DAYS_TO_CAPTURE)) {
    await dayButton(page, day).click();
    await page.waitForTimeout(1000);
    await page.screenshot({ path: `/tmp/tp-day-${day.date}.png` });
  }
});
