import { describe, expect, it } from "vitest";
import { getStatusIndicators, type StatusIndicatorInput } from "../statusIndicators";

const base: StatusIndicatorInput = {
  engineOnline: true,
  relayStatus: { status: "connected", connected: true, token_configured: true, last_error_code: null },
  isAuthenticated: true,
  isLocalOfflineMode: false,
};

function relay(overrides: Partial<StatusIndicatorInput>) {
  return getStatusIndicators({ ...base, ...overrides }).relay;
}

describe("getStatusIndicators", () => {
  it("reports engine and relay separately when both are up", () => {
    const { engine, relay: r } = getStatusIndicators(base);
    expect(engine).toMatchObject({ tone: "ok", label: "Local engine", action: null });
    expect(r).toMatchObject({ tone: "ok", label: "Cloud relay", action: null });
    expect(r.tooltip).toContain("Online");
  });

  it("offers an engine restart when the engine is offline and leaves the relay unknown", () => {
    const { engine, relay: r } = getStatusIndicators({ ...base, engineOnline: false });
    expect(engine).toMatchObject({ tone: "warn", label: "Local engine offline", action: "restart_engine" });
    expect(r).toMatchObject({ tone: "neutral", label: "Cloud relay unknown", action: null });
  });

  it("shows a restarting engine without a second click target", () => {
    const { engine } = getStatusIndicators({ ...base, engineOnline: false, restartingEngine: true });
    expect(engine).toMatchObject({ tone: "warn", action: null });
  });

  it("distinguishes engine up + relay down (the 'app Offline, ChatGPT Online' confusion)", () => {
    const stopped = relay({
      relayStatus: { status: "stopped", connected: false, token_configured: true, last_error_code: null },
    });
    expect(stopped).toMatchObject({ tone: "warn", label: "Cloud relay stopped", action: "reconnect_relay" });

    const reconnecting = relay({
      relayStatus: { status: "reconnecting", connected: false, token_configured: true, last_error_code: null },
    });
    expect(reconnecting).toMatchObject({ label: "Cloud relay reconnecting", action: "reconnect_relay" });

    expect(
      relay({ relayStatus: { status: "connecting", connected: false, token_configured: true, last_error_code: null } }),
    ).toMatchObject({ label: "Connecting relay...", action: null });
  });

  it("shows hub reject reasons instead of a reconnect button", () => {
    const r = relay({
      relayStatus: { status: "reconnecting", connected: false, token_configured: true, last_error_code: "fleet_full" },
    });
    expect(r).toMatchObject({ tone: "warn", label: "Device limit full", action: null });
    expect(r.tooltip).toContain("https://extra.yantraos.com/dashboard");
  });

  it("explains offline mode and signed-out state without a click action", () => {
    expect(relay({ isLocalOfflineMode: true })).toMatchObject({ tone: "neutral", label: "Cloud relay off", action: null });
    expect(
      relay({ relayStatus: { status: "disabled", connected: false, token_configured: true, last_error_code: null } }),
    ).toMatchObject({ tone: "neutral", label: "Cloud relay off" });
    const signedOut = relay({
      isAuthenticated: false,
      relayStatus: { status: "stopped", connected: false, token_configured: false, last_error_code: null },
    });
    expect(signedOut).toMatchObject({ tone: "neutral", action: null });
    expect(signedOut.tooltip).toContain("Not signed in");
  });

  it("shows a neutral checking state, not 'stopped', before the first relay status poll", () => {
    const r = relay({ relayStatus: null });
    expect(r).toMatchObject({ tone: "neutral", label: "Checking relay...", action: null });
    expect(r.label).not.toContain("stopped");
    expect(r.tooltip).not.toContain("Click to reconnect");
  });

  it("offers reconnect only for an explicit stopped status; unknown values stay neutral", () => {
    expect(
      relay({ relayStatus: { status: "stopped", connected: false, token_configured: true, last_error_code: null } }),
    ).toMatchObject({ tone: "warn", label: "Cloud relay stopped", action: "reconnect_relay" });
    const unknown = relay({
      relayStatus: { status: "error" as any, connected: false, token_configured: true, last_error_code: null },
    });
    expect(unknown).toMatchObject({ tone: "neutral", label: "Cloud relay unknown", action: null });
    expect(unknown.tooltip).toContain("doesn't recognize");
  });

  it("keeps the hub reject reason while the relay retries in 'connecting'", () => {
    const r = relay({
      relayStatus: { status: "connecting", connected: false, token_configured: true, last_error_code: "fleet_full" },
    });
    expect(r).toMatchObject({ tone: "warn", label: "Device limit full", action: null });
  });

  it("gives every engine/relay combination a distinct relay label or tooltip", () => {
    const seen = new Set<string>();
    const cases: Partial<StatusIndicatorInput>[] = [
      {},
      { engineOnline: false },
      { isLocalOfflineMode: true },
      { isAuthenticated: false, relayStatus: { status: "stopped", connected: false, token_configured: false, last_error_code: null } },
      { relayStatus: { status: "stopped", connected: false, token_configured: true, last_error_code: null } },
      { relayStatus: { status: "reconnecting", connected: false, token_configured: true, last_error_code: null } },
      { relayStatus: { status: "reconnecting", connected: false, token_configured: true, last_error_code: "invalid_key" } },
      { relayStatus: { status: "connecting", connected: false, token_configured: true, last_error_code: null } },
      { relayStatus: null },
      { relayStatus: { status: "error" as any, connected: false, token_configured: true, last_error_code: null } },
    ];
    for (const c of cases) {
      const r = relay(c);
      seen.add(`${r.label}|${r.tooltip}`);
    }
    expect(seen.size).toBe(cases.length);
  });
});
