import { expect, test } from "@playwright/test";

for (const viewport of [
  { width: 1440, height: 900 },
  { width: 390, height: 730 },
  { width: 320, height: 568 },
]) {
  test(`place card does not cover map controls at ${viewport.width}px`, async ({
    page,
  }) => {
    await page.setViewportSize(viewport);
    await page.route("**/api/**", async (route) => {
      const url = new URL(route.request().url());
      if (url.pathname === "/api/trip") {
        return route.fulfill({
          json: {
            trip: {
              metadata: { id: "fixture", title: "Fixture trip" },
              days: [],
              people: [],
              bases: [],
              reservations: [
                {
                  id: "poi",
                  type: "activity",
                  title: "Test place",
                  place_id: "poi",
                  metadata: {},
                },
              ],
              places: {
                poi: { id: "poi", name: "Test place", lat: 22.6, lng: 120.3 },
              },
            },
            legs: {},
            gaps: [],
            execution_check: {
              status: "not_configured",
              scope: "fixture",
              issues: [],
            },
          },
        });
      }
      if (url.pathname === "/api/maps-key") {
        return route.fulfill({
          json: {
            key: "",
            amap_js_key: "fixture",
            available_providers: ["amap"],
          },
        });
      }
      await route.fulfill({ json: {} });
    });
    // Keep the real map component mounted without external SDK credentials.
    await page.route("https://webapi.amap.com/**", async () => {});
    await page.goto("/", { waitUntil: "domcontentloaded" });
    const controls = page.getByTestId("map-controls");
    await expect(controls).toBeVisible();
    await page.evaluate(async () => {
      const moduleUrl = "/src/stores/ui.ts";
      const { useUIStore } = await import(moduleUrl);
      useUIStore.getState().setSelectedItem("poi");
    });
    const preview = page.getByTestId("place-preview");
    await expect(preview).toBeVisible();
    const toolbar = (await controls.boundingBox())!;
    const card = (await preview.boundingBox())!;
    expect(card.y).toBeGreaterThanOrEqual(toolbar.y + toolbar.height);
    expect(card.x).toBeGreaterThanOrEqual(0);
    expect(card.x + card.width).toBeLessThanOrEqual(viewport.width);
    expect(
      await page
        .getByText(/尚未校验可执行性|Executability not checked/)
        .count(),
    ).toBe(0);
    await preview.getByRole("button", { name: /关闭面板|Close panel/ }).click();
    await expect(preview).toBeHidden();
  });
}
