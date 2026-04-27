import { describe, expect, it } from "vitest";

import {
  colorForDay,
  formatCurrency,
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
  it("renders minutes under one hour", () => {
    expect(formatDuration(30 * 60)).toBe("30 min");
  });
  it("renders whole hours", () => {
    expect(formatDuration(2 * 3600)).toBe("2h");
  });
  it("renders mixed h+m", () => {
    expect(formatDuration(2 * 3600 + 15 * 60)).toBe("2h 15m");
  });
  it("returns empty for null/zero/negative", () => {
    expect(formatDuration(null)).toBe("");
    expect(formatDuration(0)).toBe("");
    expect(formatDuration(-5)).toBe("");
  });
});

describe("formatCurrency", () => {
  it("formats USD by default", () => {
    expect(formatCurrency(1234)).toBe("$1,234");
  });
  it("returns empty for null", () => {
    expect(formatCurrency(null)).toBe("");
  });
});

describe("colorForDay", () => {
  it("cycles through palette", () => {
    expect(colorForDay(0)).toBeTruthy();
    expect(colorForDay(0)).toBe(colorForDay(12)); // 12-color cycle
  });
});
