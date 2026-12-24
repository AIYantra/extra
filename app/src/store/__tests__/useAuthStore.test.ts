import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { useAuthStore } from "../useAuthStore";
import type { ExtraUser } from "../../services/authClient";

const user: ExtraUser = {
  id: "usr_test",
  email: "tester@example.com",
  username: "tester",
  plan: "free",
  relay_token: "extra_rel_test_token_value",
};

function requestedUrls(mock: ReturnType<typeof vi.fn>): string[] {
  return mock.mock.calls.map(([input]) => String(input instanceof Request ? input.url : input));
}

describe("useAuthStore.setAuth", () => {
  let fetchMock: ReturnType<typeof vi.fn>;

  beforeEach(() => {
    fetchMock = vi.fn(async () => new Response(JSON.stringify({}), { status: 200 }));
    vi.stubGlobal("fetch", fetchMock);
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("signs in without sending a pair-device request (CP-01)", async () => {
    useAuthStore.getState().setAuth("jwt_test_token", user);
    // Let the fire-and-forget background requests (daemon sync) run.
    await new Promise((resolve) => setTimeout(resolve, 20));

    const urls = requestedUrls(fetchMock);
    expect(urls.length).toBeGreaterThan(0);
    expect(urls.some((url) => url.includes("/api/auth/pair-device"))).toBe(false);

    const state = useAuthStore.getState();
    expect(state.isAuthenticated).toBe(true);
    expect(state.relayToken).toBe("extra_rel_test_token_value");
  });
});
