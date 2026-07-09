import { afterEach, describe, expect, it } from "vitest";

import {
  detectLocale,
  localeFromUrl,
  pickLocalized,
  syncUrlLocale,
} from "./locale";

afterEach(() => {
  window.history.replaceState(null, "", "/");
});

describe("localeFromUrl", () => {
  it("reads a valid ?lang param", () => {
    window.history.replaceState(null, "", "/?lang=zh");
    expect(localeFromUrl()).toBe("zh");
  });
  it("ignores an unknown value", () => {
    window.history.replaceState(null, "", "/?lang=fr");
    expect(localeFromUrl()).toBeNull();
  });
  it("returns null when absent", () => {
    window.history.replaceState(null, "", "/");
    expect(localeFromUrl()).toBeNull();
  });
});

describe("syncUrlLocale", () => {
  it("adds ?lang for non-English and cleans it for English", () => {
    syncUrlLocale("zh");
    expect(new URL(window.location.href).searchParams.get("lang")).toBe("zh");
    syncUrlLocale("en");
    expect(new URL(window.location.href).searchParams.get("lang")).toBeNull();
  });
});

describe("detectLocale", () => {
  it("prefers the URL over everything else", () => {
    window.localStorage.setItem("tp.locale", "en");
    window.history.replaceState(null, "", "/?lang=zh");
    expect(detectLocale()).toBe("zh");
    window.localStorage.removeItem("tp.locale");
  });
});

describe("pickLocalized", () => {
  it("falls back to the other language when one is missing", () => {
    expect(pickLocalized("中文", "English", "en")).toBe("English");
    expect(pickLocalized("中文", "English", "zh")).toBe("中文");
    expect(pickLocalized("中文", null, "en")).toBe("中文"); // en missing → zh
    expect(pickLocalized(null, "English", "zh")).toBe("English"); // zh missing → en
  });
});
