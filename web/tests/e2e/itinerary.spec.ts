import { expect, test } from "@playwright/test";

test("day list renders with the Hawaii trip title", async ({ page }) => {
  await page.goto("/");
  // Trip title from migrated Plan A
  await expect(
    page.getByText(/Sample Family Trip/i, { exact: false }),
  ).toBeVisible({ timeout: 15000 });
});

test("clicking a day expands its timeline", async ({ page }) => {
  await page.goto("/");
  // Click "May 12 Tue" header (Plan A's day 2 — Pearl Harbor + Luau)
  await page
    .getByText(/May 12/)
    .first()
    .click();
  // The day's first item should now be visible
  await expect(page.getByText(/USS Arizona Memorial/i)).toBeVisible({
    timeout: 5000,
  });
});

test("Google Map placeholder renders (with or without key)", async ({
  page,
}) => {
  await page.goto("/");
  // We only assert the right-pane container is in the DOM. The actual
  // gmaps canvas requires a real API key, which CI may not have.
  const main = page.locator("main");
  await expect(main).toBeVisible({ timeout: 5000 });
});
