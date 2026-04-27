import { test } from "@playwright/test";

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

  await page.goto("/", { waitUntil: "networkidle", timeout: 25000 });
  await page.waitForTimeout(3500);

  // Click May 14 to exercise polylines
  const may14 = page
    .locator("button")
    .filter({ hasText: /May 14/ })
    .first();
  if ((await may14.count()) > 0) {
    await may14.click();
    await page.waitForTimeout(1500);
  }

  // Click May 11 to exercise flight + world view
  const may11 = page
    .locator("button")
    .filter({ hasText: /May 11/ })
    .first();
  if ((await may11.count()) > 0) {
    await may11.click();
    await page.waitForTimeout(1500);
  }

  console.log("\n========== CONSOLE EVENTS ==========");
  for (const e of events) console.log(e);
  console.log("====================================");
});
