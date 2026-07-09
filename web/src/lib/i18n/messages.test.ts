import { describe, expect, it } from "vitest";

import { translate, translateCount } from "./messages";

describe("translate", () => {
  it("returns the locale string for a known key", () => {
    expect(translate("en", "state.loading")).toBe("Loading…");
    expect(translate("zh", "state.loading")).toBe("加载中…");
  });

  it("interpolates named params", () => {
    expect(translate("en", "traveler_other", { n: 3 })).toBe("3 people");
    expect(translate("zh", "traveler_other", { n: 3 })).toBe("3人");
  });
});

describe("translateCount", () => {
  it("picks the English singular/plural form via plural rules", () => {
    expect(translateCount("en", "item", 1)).toBe("1 item");
    expect(translateCount("en", "item", 5)).toBe("5 items");
    expect(translateCount("en", "traveler", 1)).toBe("1 person");
    expect(translateCount("en", "traveler", 2)).toBe("2 people");
  });

  it("uses the single Chinese form regardless of count", () => {
    expect(translateCount("zh", "item", 1)).toBe("1项");
    expect(translateCount("zh", "item", 9)).toBe("9项");
    expect(translateCount("zh", "traveler", 4)).toBe("4人");
  });
});
