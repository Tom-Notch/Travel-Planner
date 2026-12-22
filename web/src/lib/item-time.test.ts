import { describe, expect, it } from "vitest";
import type { Day, Item } from "./types";
import { rowTime, rowTitle, timeForRow } from "./item-time";

function item(fields: Partial<Item>): Item {
  return {
    id: "stop",
    title: "Check in",
    notes: "",
    type: "activity",
    booking_status: "unbooked",
    tags: [],
    ...fields,
  };
}

describe("timeline clock column", () => {
  it("converts exact instants to itinerary time and removes matching bilingual prefixes only", () => {
    const stop = item({
      title: "04:30–05:00 出发；否则 07:30 早餐",
      title_en: "04:30–05:00 Leave; otherwise breakfast at 07:30",
      scheduled_start: "2031-10-09T20:30:00Z",
      scheduled_end: "2031-10-09T21:00:00Z",
    });
    const t = rowTime(stop, "Asia/Taipei");
    expect(t).toEqual({ start: "04:30", end: "05:00", endDate: "" });
    expect(rowTitle(stop.title, t)).toBe("出发；否则 07:30 早餐");
    expect(rowTitle(stop.title_en!, t)).toBe(
      "Leave; otherwise breakfast at 07:30",
    );
    expect(rowTitle("05:50 Train announcement", t)).toBe(
      "05:50 Train announcement",
    );
  });
  it("keeps explicit local windows, including midnight and partial times", () => {
    const stop = item({
      scheduled_start: "2031-10-10T01:00:00Z",
      time_window: { start: "00:00:00", end: "02:30:00" },
    });
    expect(rowTime(stop).start).toBe("00:00");
    expect(rowTime(item({ time_window: { end: "12:15:00" } })).end).toBe(
      "12:15",
    );
  });
  it("keeps the local arrival date when crossing midnight", () => {
    const flight = item({
      type: "flight",
      scheduled_start: "2032-04-08T15:30:00Z",
      scheduled_end: "2032-04-08T17:10:00Z",
      dep_timezone: "Asia/Hong_Kong",
      arr_timezone: "Asia/Tokyo",
    });
    expect(rowTime(flight)).toEqual({
      start: "23:30",
      end: "02:10",
      endDate: "04-09",
    });
  });
  it("can display an unambiguous legacy range without changing source data", () => {
    const stop = item({ title: "9：05 ～ 10：15｜园区散步", title_en: "Walk" });
    const t = rowTime(stop);
    expect(rowTitle(stop.title, t)).toBe("园区散步");
    expect(t).toEqual({ start: "09:05", end: "10:15", endDate: "" });
    expect(stop.time_window).toBeUndefined();
    expect(
      rowTime(
        item({ title: "08:30–09:00 Briefing", title_en: "08:15 Briefing" }),
      ).start,
    ).toBe("");
  });
  it("does not treat inline reminders, invalid times or a duration as start clocks", () => {
    for (const title of [
      "Leave by 19:00",
      "25:40 Depart",
      "10:89 Invalid",
      "11:30 PM dinner",
      "07:20",
    ]) {
      const t = rowTime(item({ title, duration_seconds: 600 }));
      expect(t.start).toBe("");
      expect(rowTitle(title, t)).toBe(title);
    }
  });
  it("never borrows a clock from an unrelated next visit", () => {
    const leg = item({
      type: "flight",
      id: "leg",
      reservation_id: "order",
      vehicle_id: "AB12",
      to_place_id: "airport",
    });
    const ticket = item({
      title: "Booked",
      reservation_id: "order",
      vehicle_id: "AB12",
      place_id: "airport",
      scheduled_start: "2032-03-02T09:00:00+08:00",
      scheduled_end: "2032-03-02T10:10:00+08:00",
    });
    const day: Day = {
      date: "2032-03-02",
      primary_timezone: "Asia/Taipei",
      items: [leg, ticket],
      notes: "",
    };
    expect(timeForRow(day, 0, {}).end).toBe("10:10");
    expect(leg.scheduled_start).toBeUndefined();
    ticket.vehicle_id = "AB13";
    expect(timeForRow(day, 0, {}).start).toBe("");
  });
});
