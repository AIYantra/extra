import { describe, expect, it } from "vitest";
import {
  DEFAULT_APP_VERSION,
  DEFAULT_APP_VERSION_LABEL,
  PRODUCT_NAME,
  RELAY_HOST,
  getAppVersion,
  getAppVersionLabel,
  setAppVersion,
} from "../appMeta";
import { SPEED_MODE_META } from "../speedModes";

describe("appMeta", () => {
  it("normalizes and formats runtime app versions cleanly", () => {
    expect(DEFAULT_APP_VERSION_LABEL).toBe(`v${DEFAULT_APP_VERSION}`);
    expect(PRODUCT_NAME).toBe("Extra");
    expect(RELAY_HOST).toBe("extra.yantraos.com");

    setAppVersion("v0.4.4");
    expect(getAppVersion()).toBe("0.4.4");
    expect(getAppVersionLabel()).toBe("v0.4.4");

    setAppVersion("");
    expect(getAppVersion()).toBe("0.4.4");

    setAppVersion(DEFAULT_APP_VERSION);
    expect(getAppVersion()).toBe(DEFAULT_APP_VERSION);
  });
});

describe("SPEED_MODE_META", () => {
  it("defines complete metadata for turbo, balanced, and smart modes", () => {
    expect(Object.keys(SPEED_MODE_META).sort()).toEqual(["balanced", "smart", "turbo"]);
    expect(SPEED_MODE_META.balanced.recommended).toBe(true);
    for (const mode of Object.values(SPEED_MODE_META)) {
      expect(mode.label.length).toBeGreaterThan(0);
      expect(mode.shortDesc.length).toBeGreaterThan(0);
      expect(mode.desc.length).toBeGreaterThan(0);
    }
  });
});
