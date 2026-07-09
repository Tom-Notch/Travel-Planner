import { describe, expect, it } from "vitest";

import {
  colorForDay,
  formatCurrency,
  formatDate,
  formatDuration,
  formatTime,
} from "./utils";

describe("formatTime", () => {
  it("strips seconds from HH:MM:SS", () => {
    expect(formatTime("09:30:00")).toBe("09:30");
  });
  it("returns empty string for null/undefined", () => {
    expect(formatTime(null)).toBe("");
    expect(formatTime(undefined)).toBe("");
  });
});

describe("formatDuration", () => {
  it("renders English minutes/hours", () => {
    expect(formatDuration(30 * 60, "en")).toBe("30 min");
    expect(formatDuration(2 * 3600, "en")).toBe("2h");
    expect(formatDuration(2 * 3600 + 15 * 60, "en")).toBe("2h 15m");
  });
  it("renders Chinese minutes/hours", () => {
    expect(formatDuration(30 * 60, "zh")).toBe("30分钟");
    expect(formatDuration(2 * 3600, "zh")).toBe("2小时");
    expect(formatDuration(2 * 3600 + 15 * 60, "zh")).toBe("2小时15分");
  });
  it("returns empty for null/zero/negative", () => {
    expect(formatDuration(null, "en")).toBe("");
    expect(formatDuration(0, "en")).toBe("");
    expect(formatDuration(-5, "en")).toBe("");
  });
});

describe("formatDate", () => {
  it("localizes weekday + month/day", () => {
    // 2026-07-12 is a Sunday.
    expect(formatDate("2026-07-12", "en")).toEqual({
      weekday: "Sun",
      monthDay: "Jul 12",
    });
    const zh = formatDate("2026-07-12", "zh");
    expect(zh.weekday).toContain("日"); // 周日 / 星期日
    expect(zh.monthDay).toContain("7"); // 7月12日
    expect(zh.monthDay).toContain("月");
  });
});

describe("formatCurrency", () => {
  it("formats USD in English", () => {
    expect(formatCurrency(1234, "USD", "en")).toBe("$1,234");
  });
  it("returns empty for null", () => {
    expect(formatCurrency(null, "USD", "en")).toBe("");
  });
});

describe("colorForDay", () => {
  it("cycles through palette", () => {
    expect(colorForDay(0)).toBeTruthy();
    expect(colorForDay(0)).toBe(colorForDay(12)); // 12-color cycle
  });
});
