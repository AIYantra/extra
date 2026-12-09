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
import { SkillsCatalogView } from "../../components/dashboard/SkillsCatalogView";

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
});
