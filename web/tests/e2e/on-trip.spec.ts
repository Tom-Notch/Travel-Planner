import { expect, test } from "@playwright/test";

for (const width of [390, 1280]) {
  test(
    "on-trip preview, day weather and stored bags at " + width,
    async ({ page }) => {
      await page.setViewportSize({ width, height: 800 });
      const day = {
        date: "2032-03-05",
        title: "Island replay",
        primary_timezone: "Asia/Taipei",
        completed_through: "arrived",
        changes: ["− Swap rooms", "≤ 14:45 · Lodge · 60 min"],
        items: [
          {
            id: "arrived",
            type: "activity",
            place_id: "inn",
            title: "Arrived",
            done: true,
            tags: [],
          },
          {
            id: "walk",
            title: "Walk",
            type: "transit",
            mode: "walking",
            from_place_id: "inn",
            to_place_id: "market",
            tags: [],
            time_window: { start: "12:45", end: "13:00" },
            luggage: { pieces: 2, stored_at: "inn" },
            polyline: "_p~iF~ps|U_ulLnnqC",
          },
        ],
        forecasts: [
          {
            place_id: "inn",
            local_date: "2032-03-05",
            low_c: 6,
            high_c: 14,
            wind_kmh: 36,
            rain_pct: 60,
            checked_at: "2032-03-04T10:00:00Z",
            source: "Fixture",
            wear: "带防雨外套",
            wear_en: "Pack a waterproof shell",
          },
        ],
      };
      await page.route("**/api/**", (route) => {
        const path = new URL(route.request().url()).pathname;
        if (path === "/api/trip")
          return route.fulfill({
            json: {
              trip: {
                metadata: { title: "Test trip", id: "test" },
                people: [],
                bases: [],
                reservations: [],
                places: {
                  inn: { id: "inn", name: "Lodge", lat: 23.5, lng: 120.5 },
                  market: {
                    id: "market",
                    name: "Night market",
                    lat: 23.51,
                    lng: 120.51,
                  },
                },
                days: [day],
              },
              legs: {},
              gaps: [],
            },
          });
        return route.fulfill({
          json:
            path === "/api/maps-key"
              ? { key: "", available_providers: [] }
              : {},
        });
      });
      await page.goto("/", { waitUntil: "domcontentloaded" });
      const brief = page.locator('[data-testid="day-brief"]:visible');
      const button =
        width < 768
          ? page.locator("button[aria-pressed]:visible").last()
          : page.getByRole("button", { name: /Island replay/ });
      await expect(button).toBeVisible();
      if (!(await brief.count())) await button.click();
      await expect(brief).toContainText("Night market");
      await expect(brief).toContainText("× 2");
      await brief.locator("summary").first().click();
      await expect(
        brief.getByText(/waterproof shell|带防雨外套/),
      ).toBeVisible();
      await brief.locator("summary").last().click();
      await expect(brief.getByText(/Swap rooms/)).toBeVisible();
      expect(
        await brief.evaluate((el) => el.scrollWidth <= el.clientWidth + 1),
      ).toBeTruthy();
    },
  );
}
