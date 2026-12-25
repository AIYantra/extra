import { describe, expect, it } from "vitest";
import { getRelayRejectInfo } from "../relayReject";

describe("getRelayRejectInfo", () => {
  it("maps each hub reject code to a short label and next step while reconnecting", () => {
    const expected: Record<string, string> = {
      invalid_key: "Relay key not recognized",
      fleet_full: "Device limit full",
      account_inactive: "Account inactive",
      auth_required: "Not signed in",
    };
    for (const [code, label] of Object.entries(expected)) {
      const info = getRelayRejectInfo({ status: "reconnecting", last_error_code: code as any });
      expect(info?.code).toBe(code);
      expect(info?.label).toBe(label);
      expect(info?.nextStep.length).toBeGreaterThan(20);
    }
    expect(getRelayRejectInfo({ status: "reconnecting", last_error_code: "fleet_full" })?.nextStep).toContain(
      "https://extra.yantraos.com/dashboard",
    );
  });

  it("returns null without a code, with an unknown code, or when not reconnecting", () => {
    expect(getRelayRejectInfo(null)).toBeNull();
    expect(getRelayRejectInfo({ status: "reconnecting", last_error_code: null })).toBeNull();
    expect(getRelayRejectInfo({ status: "reconnecting", last_error_code: "something_new" as any })).toBeNull();
    expect(getRelayRejectInfo({ status: "connected", last_error_code: "fleet_full" })).toBeNull();
  });

  it("keeps the reject reason while the next retry is connecting (no flicker)", () => {
    const reconnecting = getRelayRejectInfo({ status: "reconnecting", last_error_code: "fleet_full" });
    const connecting = getRelayRejectInfo({ status: "connecting", last_error_code: "fleet_full" });
    expect(connecting).not.toBeNull();
    expect(connecting).toEqual(reconnecting);
    expect(connecting?.label).toBe("Device limit full");

    expect(getRelayRejectInfo({ status: "connecting", last_error_code: null })).toBeNull();
    expect(getRelayRejectInfo({ status: "connecting", last_error_code: undefined })).toBeNull();
    expect(getRelayRejectInfo({ status: "stopped", last_error_code: "fleet_full" })).toBeNull();
    expect(getRelayRejectInfo({ status: "disabled", last_error_code: "invalid_key" })).toBeNull();
  });
});
