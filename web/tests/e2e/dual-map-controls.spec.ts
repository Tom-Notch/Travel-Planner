import { expect, test, type Page } from "@playwright/test";

async function loadDualMap(page: Page, language: string) {
  await page.route("**/api/**", (route) => {
    const path = new URL(route.request().url()).pathname;
    if (path === "/api/maps-key") {
      return route.fulfill({
        json: {
          recommended_provider: "amap",
          key: "fixture",
          amap_js_key: "fixture",
          available_providers: ["amap", "google"],
        },
      });
    }
    if (path === "/api/trip") {
      return route.fulfill({
        json: {
          trip: {
            metadata: { id: "demo", title: "A very long trip across the bay" },
            people: [],
            bases: [],
            days: [],
            places: {
              pier: { id: "pier", name: "Pier", lat: 37.8, lng: -122.4 },
            },
            reservations: [
              {
                id: "pier",
                type: "activity",
                title: "Pier",
                place_id: "pier",
                metadata: {},
              },
            ],
          },
        },
      });
    }
    return route.fulfill({ json: {} });
  });
  // Hold the external SDKs in their loading state; no provider credentials.
  await page.route("https://webapi.amap.com/**", async () => {});
  await page.route("https://maps.googleapis.com/**", async () => {});
  await page.goto("/?lang=" + language, { waitUntil: "domcontentloaded" });
  await expect(page.getByTestId("map-controls").getByRole("group")).toHaveCount(
    3,
  );
  await page.evaluate(async () => {
    const store = "/src/stores/ui.ts";
    const { useUIStore } = await import(store);
    useUIStore.getState().setSelectedItem("pier");
    await document.fonts.ready;
  });
  await expect(page.getByTestId("place-preview")).toBeVisible();
}
async function checkControls(page: Page) {
  const bar = page.getByTestId("map-controls");
  const preview = page.getByTestId("place-preview");
  const failures = await bar.evaluate((root) => {
    const outer = root.getBoundingClientRect();
    const nodes = Array.from(
      root.querySelectorAll<HTMLElement>('[role="group"],[role="status"]'),
    ).filter((n) => n.offsetWidth);
    const errors: string[] = [];
    if (nodes.length !== 4) errors.push("A control is missing");
    for (const [i, n] of nodes.entries()) {
      const a = n.getBoundingClientRect();
      const label = n.getAttribute("aria-label") || n.textContent;
      if (
        a.left < outer.left ||
        a.right > outer.right ||
        n.scrollWidth > n.clientWidth + 1
      )
        errors.push(label + " clipped");
      for (const other of nodes.slice(i + 1)) {
        const b = other.getBoundingClientRect();
        const x = Math.min(a.right, b.right) - Math.max(a.left, b.left);
        const y = Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top);
        if (x > 0 && y > 0)
          errors.push(
            label +
              " overlaps " +
              (other.getAttribute("aria-label") || other.textContent) +
              " by " +
              Math.round(x) +
              "px",
          );
      }
    }
    return errors;
  });
  expect(failures).toEqual([]);
  const box = (await bar.boundingBox())!;
  expect((await preview.boundingBox())!.y).toBeGreaterThanOrEqual(
    box.y + box.height,
  );
}

for (const language of ["en", "zh"]) {
  test(
    "dual-provider controls stay usable in " + language,
    async ({ page }) => {
      await loadDualMap(page, language);
      for (const width of [390, 320, 430, 768, 900, 1024, 1440]) {
        await page.setViewportSize({
          width,
          height: width === 320 ? 568 : 820,
        });
        for (const status of ["live", "offline", "updated"]) {
          await page.evaluate(async (state) => {
            const store = "/src/stores/trip.ts";
            const { useTripStore } = await import(store);
            useTripStore.setState({
              liveStatus: state === "offline" ? "offline" : "live",
              lastUpdatedAt: state === "updated" ? Date.now() : null,
            });
            await new Promise<void>((resolve) =>
              requestAnimationFrame(() =>
                requestAnimationFrame(() => resolve()),
              ),
            );
          }, status);
          await checkControls(page);
        }
      }
      await page.setViewportSize({ width: 320, height: 568 });
      const bar = page.getByTestId("map-controls");
      const toggle = bar.getByRole("button", {
        name: language === "en" ? "中" : "EN",
        exact: true,
      });
      await toggle.click();
      await expect(toggle).toHaveAttribute("aria-pressed", "true");
      const dark = bar.getByRole("button", { name: /Dark|深色/ });
      await dark.click();
      await expect(dark).toHaveAttribute("aria-pressed", "true");
      await checkControls(page);
      await bar.getByRole("button", { name: "Google" }).click();
      await expect(bar.getByRole("button", { name: "Google" })).toHaveAttribute(
        "aria-pressed",
        "true",
      );
      await bar.getByRole("button", { name: "高德" }).click();
      await expect(bar.getByRole("button", { name: "高德" })).toHaveAttribute(
        "aria-pressed",
        "true",
      );
    },
  );
}
