import { beforeEach, describe, expect, it, vi } from "vitest";
import { buildDeliverableVaultKey } from "../vaultKeys";
import { extraDataService } from "../../services/extraDataService";
import { telemetryClient } from "../../services/telemetryClient";
import { useEngineStore } from "../../store/useEngineStore";

function installStorageStub() {
  const store = new Map<string, string>();
  vi.stubGlobal("localStorage", {
    getItem: (k: string) => store.get(k) ?? null,
    setItem: (k: string, v: string) => {
      store.set(k, String(v));
    },
    removeItem: (k: string) => {
      store.delete(k);
    },
    clear: () => {
      store.clear();
    },
  });
}

describe("buildDeliverableVaultKey", () => {
  it("normalizes Windows paths, strips workspace prefix, and blocks traversal", () => {
    const key = buildDeliverableVaultKey(
      "report.xlsx",
      "C:\\Users\\AdLoa\\.extra\\workspace\\q4\\report.xlsx"
    );
    expect(key).toBe("vault/q4/report.xlsx");

    const dupPrefix = buildDeliverableVaultKey(
      "summary.pdf",
      "/home/user/.extra/workspace/vault/nested/summary.pdf"
    );
    expect(dupPrefix).toBe("vault/nested/summary.pdf");

    const traversal = buildDeliverableVaultKey(
      "../../etc/passwd",
      "C:\\Users\\AdLoa\\.extra\\workspace\\..\\..\\secret\\file.txt"
    );
    expect(traversal).toBe("vault/secret/file.txt");
  });

  it("disambiguates spaces and Unicode deterministically with FNV hash tags", () => {
    const k1 = buildDeliverableVaultKey("Final Deck.pdf", "/tmp/other/Final Deck.pdf");
    const k2 = buildDeliverableVaultKey("Final_Deck.pdf", "/tmp/other/Final_Deck.pdf");
    expect(k1).toMatch(/^vault\/Final_Deck_[0-9a-f]{1,6}\.pdf$/);
    expect(k2).toBe("vault/Final_Deck.pdf");
    expect(k1).not.toBe(k2);
  });
});

describe("extraDataService Batch 4 & autostart contracts", () => {
  beforeEach(() => {
    installStorageStub();
    vi.restoreAllMocks();
  });

  it("handles parseSafeJson error responses and non-JSON fallback cleanly", async () => {
    vi.spyOn(telemetryClient, "authHeaders").mockResolvedValue({
      "X-Extra-Client": "WebStation",
      Authorization: "Bearer tok_b4",
      "Content-Type": "application/json",
    });

    vi.stubGlobal(
      "fetch",
      vi
        .fn()
        .mockResolvedValueOnce(
          new Response(JSON.stringify({ success: false, error: "Engine request timed out" }), {
            status: 504,
            headers: { "Content-Type": "application/json" },
          })
        )
        .mockResolvedValueOnce(
          new Response("<html>502 Bad Gateway</html>", {
            status: 502,
            headers: { "Content-Type": "text/html" },
          })
        )
    );

    const res504 = await extraDataService.runWorkflowNow("daily-flow");
    expect(res504.success).toBe(false);
    expect(res504.error).toBe("Engine request timed out");

    const resHtml = await extraDataService.deleteWorkflow("daily-flow");
    expect(resHtml.success).toBe(false);
    expect(resHtml.error).toContain("HTTP 502");
  });

  it("returns success: false on setAutostart HTTP/network failures without lying about enabled state", async () => {
    vi.spyOn(telemetryClient, "authHeaders").mockResolvedValue({
      "X-Extra-Client": "WebStation",
      Authorization: "Bearer tok_auto",
      "Content-Type": "application/json",
    });

    vi.stubGlobal(
      "fetch",
      vi
        .fn()
        .mockResolvedValueOnce(
          new Response(JSON.stringify({ error: "Access denied writing registry" }), {
            status: 403,
            headers: { "Content-Type": "application/json" },
          })
        )
        .mockRejectedValueOnce(new Error("ECONNREFUSED"))
    );

    const failHttp = await extraDataService.setAutostart(true);
    expect(failHttp.success).toBe(false);
    expect(failHttp.enabled).toBe(false);
    expect(failHttp.error).toBe("Access denied writing registry");

    const failNet = await extraDataService.setAutostart(true);
    expect(failNet.success).toBe(false);
    expect(failNet.enabled).toBe(false);
    expect(failNet.error).toBe("ECONNREFUSED");
  });

  it("attaches authHeaders across all Batch 4 workflow, schedule, and approval endpoints", async () => {
    const seenAuth: string[] = [];
    vi.spyOn(telemetryClient, "authHeaders").mockImplementation(async (custom = {}) => ({
      "X-Extra-Client": "WebStation",
      Authorization: "Bearer loop_secret_123",
      ...custom,
    }));

    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string, init?: RequestInit) => {
        const hdrs = (init?.headers || {}) as Record<string, string>;
        seenAuth.push(`${init?.method || "GET"} ${url} -> ${hdrs.Authorization || "MISSING"}`);
        if (String(url).includes("/api/extra/workflows") && (!init?.method || init.method === "GET")) {
          return new Response(JSON.stringify({ success: true, workflows: [], recorder: { recording: false, slug: "", hook_mode: "idle", captured_events: 0, suppressed_secret_events: 0 } }), { status: 200 });
        }
        if (String(url).includes("/api/extra/schedules") && (!init?.method || init.method === "GET")) {
          return new Response(JSON.stringify({ success: true, schedules: [] }), { status: 200 });
        }
        if (String(url).includes("/api/extra/approvals") && !String(url).includes("/resolve")) {
          return new Response(JSON.stringify({ success: true, pending: [] }), { status: 200 });
        }
        return new Response(JSON.stringify({ success: true }), { status: 200 });
      })
    );

    await extraDataService.fetchWorkflows();
    await extraDataService.startWorkflowRecording({ slug: "wf-a", install_os_hooks: false });
    await extraDataService.stopWorkflowRecording("wf-a");
    await extraDataService.runWorkflowNow("wf-a", { dry_run: true });
    await extraDataService.deleteWorkflow("wf-a");
    await extraDataService.fetchSchedules();
    await extraDataService.createSchedule({ slug: "wf-a", cron_expr: "@daily" });
    await extraDataService.toggleSchedule("sched_1", false);
    await extraDataService.deleteSchedule("sched_1");
    await extraDataService.fetchPendingApprovals();
    await extraDataService.resolvePendingApproval("aa11bb22cc33", "approved");

    expect(seenAuth).toHaveLength(11);
    for (const entry of seenAuth) {
      expect(entry).toContain("Bearer loop_secret_123");
    }
  });

  it("attaches authHeaders across all 8 Batch 4 memory, sync, and vault methods", async () => {
    const seenAuth: string[] = [];
    vi.spyOn(telemetryClient, "authHeaders").mockImplementation(async (custom = {}) => ({
      "X-Extra-Client": "WebStation",
      Authorization: "Bearer loop_secret_b4",
      ...custom,
    }));

    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string, init?: RequestInit) => {
        const hdrs = (init?.headers || {}) as Record<string, string>;
        seenAuth.push(`${init?.method || "GET"} ${url} -> ${hdrs.Authorization || "MISSING"}`);
        return new Response(JSON.stringify({ success: true, items: [] }), { status: 200 });
      })
    );

    await extraDataService.fetchMemoryStatus();
    await extraDataService.migrateLegacyKuzu(false);
    await extraDataService.fetchSyncStatus(false);
    await extraDataService.runCloudSync({ push: true, pull: false });
    await extraDataService.setE2eeLock("status");
    await extraDataService.fetchVaultManifest();
    await extraDataService.uploadVaultItem({ key: "vault/demo.txt", content: "hi" });
    await extraDataService.deleteVaultItem("vault/demo.txt");

    expect(seenAuth).toHaveLength(8);
    for (const entry of seenAuth) {
      expect(entry).toContain("Bearer loop_secret_b4");
    }
  });

  it("extracts errors[0] on HTTP 400 sync_now payload instead of truncating raw JSON", async () => {
    vi.spyOn(telemetryClient, "authHeaders").mockImplementation(async (custom = {}) => ({
      "X-Extra-Client": "WebStation",
      Authorization: "Bearer loop_secret_sync_err",
      ...custom,
    }));

    const prettyBody = JSON.stringify(
      {
        success: false,
        errors: ["Free Cloud Vault backup quota exceeded (100 MB limit)."],
        sync_pro_required: false,
      },
      null,
      2
    );
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => new Response(prettyBody, { status: 400 }))
    );

    const res = await extraDataService.runCloudSync({ push: true, pull: true });
    expect(res.success).toBe(false);
    expect(res.error).toBe("Free Cloud Vault backup quota exceeded (100 MB limit).");
    expect(res.error).not.toContain('{\n  "success"');
    expect(res.errors).toEqual(["Free Cloud Vault backup quota exceeded (100 MB limit)."]);
  });
});

describe("useEngineStore rollback guarantees", () => {
  beforeEach(() => {
    installStorageStub();
    vi.restoreAllMocks();
    useEngineStore.setState({
      isPanicActive: false,
      isExecuting: true,
      speedMode: "balanced",
      activeMission: "Running task",
    });
  });

  it("rolls back panicStop, resumePilot, and setSpeedMode when backend confirmation fails", async () => {
    const panicSpy = vi.spyOn(telemetryClient, "sendPanicStop").mockResolvedValue(false);
    const okPanic = await useEngineStore.getState().panicStop();
    expect(okPanic).toBe(false);
    expect(panicSpy).toHaveBeenCalledTimes(1);
    expect(useEngineStore.getState().isPanicActive).toBe(false);

    useEngineStore.setState({ isPanicActive: true });
    vi.spyOn(telemetryClient, "sendResume").mockResolvedValue(false);
    const okResume = await useEngineStore.getState().resumePilot();
    expect(okResume).toBe(false);
    expect(useEngineStore.getState().isPanicActive).toBe(true);

    vi.spyOn(telemetryClient, "setSpeedMode").mockResolvedValue(false);
    const okSpeed = await useEngineStore.getState().setSpeedMode("turbo");
    expect(okSpeed).toBe(false);
    expect(useEngineStore.getState().speedMode).toBe("balanced");
  });

  it("updates panic and speed state cleanly when backend confirms", async () => {
    vi.spyOn(telemetryClient, "sendPanicStop").mockResolvedValue(true);
    expect(await useEngineStore.getState().panicStop()).toBe(true);
    expect(useEngineStore.getState().isPanicActive).toBe(true);

    vi.spyOn(telemetryClient, "sendResume").mockResolvedValue(true);
    expect(await useEngineStore.getState().resumePilot()).toBe(true);
    expect(useEngineStore.getState().isPanicActive).toBe(false);

    vi.spyOn(telemetryClient, "setSpeedMode").mockResolvedValue(true);
    expect(await useEngineStore.getState().setSpeedMode("smart")).toBe(true);
    expect(useEngineStore.getState().speedMode).toBe("smart");
  });
});

describe("authClient CSPRNG fallback credential generation", () => {
  it("uses crypto.getRandomValues instead of Math.random and fails closed if missing", async () => {
    const { generateSecureFallbackPassword } = await import("../../services/authClient");
    const mathSpy = vi.spyOn(Math, "random");

    const pw1 = generateSecureFallbackPassword();
    const pw2 = generateSecureFallbackPassword();
    expect(pw1).toMatch(/^ExtraPass_[A-Za-z0-9]{18}!A1$/);
    expect(pw2).toMatch(/^ExtraPass_[A-Za-z0-9]{18}!A1$/);
    expect(pw1).not.toBe(pw2);
    expect(mathSpy).not.toHaveBeenCalled();

    const origCrypto = globalThis.crypto;
    vi.stubGlobal("crypto", undefined);
    try {
      expect(() => generateSecureFallbackPassword()).toThrow(
        /Cryptographically secure random generator/
      );
    } finally {
      vi.stubGlobal("crypto", origCrypto);
    }
  });
});
