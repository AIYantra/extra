import { beforeEach, describe, expect, it, vi } from "vitest";
import { renderToStaticMarkup } from "react-dom/server";
import { TooltipProvider } from "@/components/ui/tooltip";

const mockState = vi.hoisted(() => ({
  isTauri: false,
  isServerOnline: true,
  serverStatus: "online" as const,
  isPanicActive: true,
  activeMode: "chat" as const,
  speedMode: "balanced" as const,
  theme: "light" as const,
  telemetry: {
    active_pilot: "Extra Engine",
    target_window: "Desktop Workspace",
    target_pid: 0,
    target_proc: "System",
    latency_ms: 4,
    memory_mb: 128,
    tokens_saved: 0,
    cost_saved_usd: 0,
    tasks_completed: 0,
    actions_dispatched: 0,
    is_paused: true,
  },
  tasksCompleted: 0,
  actionsDispatched: 0,
  activeTool: "Standing by",
  isInitialized: true,
  lastPanicTimestamp: null,
  lastSyncedAt: null,
  isExecuting: false,
  activeMission: null,
  executionStartTime: null,
  activeStep: null,
  runs: [],
  deliverables: [],
  windows: [],
  skills: [],
  inspectElements: [],
  lastAction: null,
  init: async () => () => {},
  panicStop: async () => true,
  resumePilot: async () => true,
  setTheme: () => {},
  setActiveMode: () => {},
  setSpeedMode: async () => true,
  refreshTelemetry: async () => {},
  fetchRuns: async () => {},
  fetchLineage: async () => {},
  fetchWindows: async () => {},
  fetchSkills: async () => {},
  fetchInspect: async () => {},
  dispatchIntent: async () => ({}),
  setIsExecuting: () => {},
  setActiveStep: () => {},
}));

vi.mock("../../store/useEngineStore", () => {
  const useEngineStore = <T,>(selector?: (s: typeof mockState) => T) =>
    selector ? selector(mockState) : mockState;
  useEngineStore.getState = () => mockState;
  useEngineStore.setState = (patch: Partial<typeof mockState>) => {
    Object.assign(mockState, patch);
  };
  return { useEngineStore };
});

import { DashboardLayout } from "../../components/dashboard/DashboardLayout";
import { DashboardSidebar } from "../../components/dashboard/DashboardSidebar";
import { IntegrationsView } from "../../components/dashboard/IntegrationsView";
import { LineageVaultCard } from "../../components/dashboard/LineageVaultCard";
import { SkillsCatalogView } from "../../components/dashboard/SkillsCatalogView";
import { TaskSessionsView } from "../../components/dashboard/TaskSessionsView";

function installMinimalDomGlobals() {
  const store = new Map<string, string>();
  vi.stubGlobal("localStorage", {
    getItem: (k: string) => store.get(k) ?? null,
    setItem: (k: string, v: string) => store.set(k, String(v)),
    removeItem: (k: string) => store.delete(k),
    clear: () => store.clear(),
  });
}

describe("Dashboard SSR & state surface regression checks", () => {
  beforeEach(() => {
    installMinimalDomGlobals();
    vi.restoreAllMocks();
  });

  it("renders DashboardLayout panic banner state and SkillsCatalogView empty/idle controls cleanly", () => {
    const layoutHtml = renderToStaticMarkup(
      <TooltipProvider>
        <DashboardLayout />
      </TooltipProvider>
    );
    expect(layoutHtml).toContain("Extra is paused");
    expect(layoutHtml).toContain("Resume");
    expect(layoutHtml).toContain("Search commands...");

    const catalogHtml = renderToStaticMarkup(<SkillsCatalogView />);
    expect(catalogHtml).toContain("Skills &amp; Playbooks");
    expect(catalogHtml).toContain("Workflows (0)");
    expect(catalogHtml).toContain("Reset Filters");
  });

  it("ISSUE-002 / ISSUE-003: renders accessible aria-labels on collapsed sidebar nav buttons and wraps Integrations track tabs", () => {
    const sidebarHtml = renderToStaticMarkup(
      <TooltipProvider>
        <DashboardSidebar
          currentTab="overview"
          onSelectTab={() => {}}
          collapsed={true}
          onToggleCollapsed={() => {}}
        />
      </TooltipProvider>
    );
    for (const label of [
      "Dashboard",
      "Tools &amp; Skills",
      "Memory Graph",
      "History",
      "Integrations",
      "Settings &amp; Health",
    ]) {
      expect(sidebarHtml).toContain(`aria-label="${label}"`);
    }
    expect(sidebarHtml).toContain('aria-label="Expand sidebar"');

    const integrationsHtml = renderToStaticMarkup(<IntegrationsView />);
    expect(integrationsHtml).toContain("flex-wrap items-center gap-2 border-b");
    expect(integrationsHtml).toContain("whitespace-nowrap");
  });

  it("ISSUE-001: TaskSessionsView renders safely when session rows omit optional/numeric fields like tokens_saved", () => {
    const partialSession = {
      id: "run_partial_1",
      title: "Mission: Export Invoice",
      app: "Calculator",
      location: "127.0.0.1",
      date: "2m ago",
      duration: "0.8s",
      status: "Success",
    } as any;
    const html = renderToStaticMarkup(<TaskSessionsView initialSessions={[partialSession]} />);
    expect(html).toContain("Export Invoice");
    expect(html).toContain("Calculator");
  });

  it("renders LineageVaultCard with aligned 100 MB Free Vault badge by default", () => {
    const vaultHtml = renderToStaticMarkup(
      <TooltipProvider>
        <LineageVaultCard />
      </TooltipProvider>
    );
    expect(vaultHtml).toContain("AWS S3 Encrypted Vault");
    expect(vaultHtml).toContain("Cloud Free · 100 MB");
  });
});
