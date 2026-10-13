import type { Locator, Page } from "@playwright/test";

/** A bilingual label as authored in a plan: `title` plus optional English. */
export interface Label {
  title: string | null;
  title_en?: string | null;
}

export interface ActiveDay extends Label {
  date: string;
  items: Label[];
}

export interface ActiveTrip {
  metadata: Label;
  days: ActiveDay[];
}

/**
 * Fetch the active plan through the dev-server proxy, as the UI does, so the
 * local e2e specs read their expectations from whatever plan is loaded instead
 * of hard-coding one trip.
 *
 * @param page - Page whose request context reaches the dev server.
 * @returns The active trip, or `null` when the backend is not answering.
 */
export async function activeTrip(page: Page): Promise<ActiveTrip | null> {
  const response = await page.request.get("/api/trip");
  if (!response.ok()) return null;
  return ((await response.json()) as { trip: ActiveTrip }).trip;
}

/**
 * Match either language of a label, so the specs pass in both UI locales.
 *
 * @param label - Authored label.
 * @returns A regex matching the Chinese or English text.
 */
export function eitherLanguage(label: Label): RegExp {
  const escape = (text: string): string =>
    text.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  const variants: string[] = [label.title, label.title_en].filter(
    (text): text is string => Boolean(text),
  );
  return new RegExp(variants.map(escape).join("|"));
}

/**
 * Days whose header shows a title, in plan order.
 *
 * @param trip - Active trip.
 * @returns The titled days.
 */
export function titledDays(trip: ActiveTrip): ActiveDay[] {
  return trip.days.filter((day) => Boolean(day.title));
}

/**
 * The day-list header button that expands `day`.
 *
 * @param page - Page showing the day list.
 * @param day - Titled day to find.
 * @returns Locator for the first matching header button.
 */
export function dayButton(page: Page, day: ActiveDay): Locator {
  return page
    .locator("button")
    .filter({ hasText: eitherLanguage(day) })
    .first();
}
