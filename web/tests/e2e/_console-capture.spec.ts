import { test } from "@playwright/test";

import { activeTrip, dayButton, titledDays } from "./active-trip";

test.skip(!!process.env.CI, "local only");

test("capture browser console messages", async ({ page }) => {
  const events: string[] = [];
  page.on("console", (msg) => {
    const t = msg.type();
    if (t === "error" || t === "warning") {
      events.push(`[${t}] ${msg.text()}`);
    }
  });
  page.on("pageerror", (e) => events.push(`[pageerror] ${e.message}`));
  page.on("requestfailed", (req) =>
    events.push(`[requestfailed] ${req.url()} - ${req.failure()?.errorText}`),
  );

  const trip = await activeTrip(page);
  // /api/events keeps a live-update stream open, so the network never idles.
  await page.goto("/", { waitUntil: "load", timeout: 25000 });
  await page.waitForTimeout(3500);

  // Expand the first couple of days of the active plan to exercise routes.
  const days = trip === null ? [] : titledDays(trip);
  for (const day of days.slice(0, 2)) {
    await dayButton(page, day).click();
    await page.waitForTimeout(1500);
  }

  console.log("\n========== CONSOLE EVENTS ==========");
  for (const e of events) console.log(e);
  console.log("====================================");
});
