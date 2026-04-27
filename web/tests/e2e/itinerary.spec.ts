import { expect, test } from "@playwright/test";

// Tests that need the FastAPI backend running (data flow). CI doesn't spin
// up the backend, so these are skipped there; they run locally.
const needsBackend = test.extend({});
needsBackend.skip(!!process.env.CI, "needs backend; runs locally");

needsBackend(
  "day list renders with the Hawaii trip title",
  async ({ page }) => {
    await page.goto("/");
    await expect(
      page.getByText(/Sample Family Trip/i, { exact: false }),
    ).toBeVisible({ timeout: 15000 });
  },
);

needsBackend("clicking a day expands its timeline", async ({ page }) => {
  await page.goto("/");
  await page
    .getByText(/May 12/)
    .first()
    .click();
  await expect(page.getByText(/USS Arizona Memorial/i)).toBeVisible({
    timeout: 5000,
  });
});

// Backend-free smoke: the page shell renders even when /api fails.
test("page shell renders without backend", async ({ page }) => {
  await page.goto("/");
  // The body itself should be present and reachable.
  await expect(page.locator("body")).toBeVisible({ timeout: 10000 });
});
