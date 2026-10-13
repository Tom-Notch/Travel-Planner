import { expect, type Page, test } from "@playwright/test";

import {
  activeTrip,
  type ActiveTrip,
  dayButton,
  eitherLanguage,
  titledDays,
} from "./active-trip";

// Tests that need the FastAPI backend running (data flow). CI doesn't spin
// up the backend, so these are skipped there; they run locally against the
// active plan and read the text they expect from /api/trip.
const needsBackend = test.extend({});
needsBackend.skip(!!process.env.CI, "needs backend; runs locally");

async function requireTrip(page: Page): Promise<ActiveTrip> {
  const trip = await activeTrip(page);
  if (trip === null) {
    throw new Error("GET /api/trip failed; start `travel-planner serve` first");
  }
  return trip;
}

needsBackend("day list renders the active trip's title", async ({ page }) => {
  const trip = await requireTrip(page);
  await page.goto("/");
  await expect(
    page.getByRole("heading", {
      level: 1,
      name: eitherLanguage(trip.metadata),
    }),
  ).toBeVisible({ timeout: 15000 });
});

needsBackend("clicking a day expands its timeline", async ({ page }) => {
  const trip = await requireTrip(page);
  const day = titledDays(trip).find((candidate) => candidate.items.length > 0);
  if (day === undefined) {
    needsBackend.skip(true, "the active plan has no titled day with items");
    return;
  }
  const item = day.items[day.items.length - 1];
  await page.goto("/");
  await dayButton(page, day).click();
  await expect(page.getByText(eitherLanguage(item)).first()).toBeVisible({
    timeout: 5000,
  });
});

// Backend-free smoke: the page shell renders even when /api fails.
test("page shell renders without backend", async ({ page }) => {
  await page.goto("/");
  // The body itself should be present and reachable.
  await expect(page.locator("body")).toBeVisible({ timeout: 10000 });
});
