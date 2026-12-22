import { expect, test } from "@playwright/test";

for (const width of [390, 1280]) {
  test(
    "one fixed clock column for every itinerary type at " + width,
    async ({ page }) => {
      const items = [
        {
          id: "stop",
          type: "activity",
          title: "09:15–12:15 办理值机",
          title_en: "09:15–12:15 Check in",
          scheduled_start: "2032-06-05T01:15:00Z",
          scheduled_end: "2032-06-05T04:15:00Z",
        },
        {
          id: "leg",
          type: "flight",
          mode: "flight",
          from_place_id: "a",
          to_place_id: "b",
          title: "Flight",
          time_window: { start: "12:15:00", end: "13:45:00" },
        },
        {
          id: "local",
          type: "transit",
          mode: "train",
          from_place_id: "b",
          to_place_id: "c",
          title: "Train",
          time_window: { start: "15:00", end: "15:30" },
        },
        { id: "loose", type: "meal", title: "Dinner" },
      ].map((i) => ({ ...i, tags: [], notes: "", booking_status: "unbooked" }));
      const day = {
        date: "2032-06-05",
        title: "Clock test",
        primary_timezone: "Asia/Taipei",
        items,
      };
      const trip = {
        metadata: { id: "sample", title: "Day test" },
        people: [],
        bases: [],
        reservations: [],
        days: [day],
        places: Object.fromEntries(
          ["a", "b", "c"].map((id) => [id, { id, name: id }]),
        ),
      };
      await page.setViewportSize({ width, height: 844 });
      await page.route("**/api/**", (r) => {
        const path = new URL(r.request().url()).pathname;
        return r.fulfill({
          json:
            path === "/api/trip"
              ? { trip, legs: {}, gaps: [] }
              : path === "/api/maps-key"
                ? { key: "", available_providers: [] }
                : {},
        });
      });
      await page.goto("/?lang=zh", { waitUntil: "domcontentloaded" });
      const mobile = width < 768;
      const toggle = mobile
        ? page.locator("button.snap-start[aria-pressed]:visible").first()
        : page.getByRole("button", { name: /Clock test/ });
      await toggle.click();
      const rails = page.locator('[data-testid="item-time"]:visible');
      await expect(rails).toHaveCount(4);
      for (const [i, range] of [
        ["09:15", "12:15"],
        ["12:15", "13:45"],
        ["15:00", "15:30"],
      ].entries()) {
        await expect(rails.nth(i).locator("time")).toHaveText(range);
      }
      await expect(rails.last()).toHaveText("机动");
      const layouts = await rails.evaluateAll((nodes) =>
        nodes.map((n) => {
          const box = n.getBoundingClientRect();
          return [
            box.width,
            Math.round(
              box.left - n.parentElement!.getBoundingClientRect().left,
            ),
            Math.round(box.left),
          ];
        }),
      );
      for (const [size, offset, x] of layouts) {
        expect(size).toBe(layouts[0][0]);
        expect(offset).toBe(layouts[0][1]);
        if (!mobile) expect(x).toBe(layouts[0][2]);
      }
      const title = page
        .locator("h4:visible")
        .filter({ hasText: /值机|Check in/ })
        .first();
      await expect(title).toHaveText("办理值机");
      await page.getByRole("button", { name: "EN", exact: true }).click();
      await expect(title).toHaveText("Check in");
      await expect(rails.first().locator("time")).toHaveText([
        "09:15",
        "12:15",
      ]);
    },
  );
}
